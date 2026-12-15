"""Filesystem and scope tests for the shared Image dock domain service."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.image_dock import (
    ImageDockError,
    ImageDockService,
    _open_validated_image,
    directory_fingerprint,
)


class MemoryLocationStore:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str, str], dict] = {}
        self.counter = 0

    def get_location(self, organization_id, project_id, host_key, feature="image"):
        row = self.rows.get((str(organization_id), str(project_id), host_key, feature))
        return dict(row) if row else None

    def upsert_location(self, **values):
        key = (
            str(values["organization_id"]),
            str(values["project_id"]),
            values["host_key"],
            values["feature"],
        )
        previous = self.rows.get(key)
        self.counter += 1
        row = {**values, "id": previous["id"] if previous else f"location-{self.counter}"}
        self.rows[key] = row
        return dict(row)

    def delete_location(self, organization_id, project_id, host_key, feature="image"):
        return self.rows.pop((str(organization_id), str(project_id), host_key, feature), None) is not None


class RepositoryStore:
    host_key = "host-a"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def list_project_repository_paths(self, organization_id):
        assert str(organization_id) == "organization-1"
        return {"project-1": str(self.root)}

    def resolve_attached_repository(self, *, organization_id, project_id, chat_session_id):
        return {
            "organization_id": str(organization_id),
            "project_id": str(project_id),
            "chat_session_id": str(chat_session_id),
            "repository_root": str(self.root),
        }


@pytest.fixture()
def domain(tmp_path: Path):
    root = tmp_path / "repository"
    root.mkdir()
    locations = MemoryLocationStore()
    service = ImageDockService(
        location_store=locations,
        repository_store=RepositoryStore(root),
    )
    project = SimpleNamespace(
        user_id="user-1",
        organization_id="organization-1",
        project_id="project-1",
    )
    session = SimpleNamespace(
        organization_id="organization-1",
        project_id="project-1",
        chat_session_id="chat-1",
    )
    return service, locations, root, project, session


def _png(path: Path, payload: bytes = b"data") -> None:
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + payload)


def test_default_is_attached_project_root_without_a_persisted_row(domain) -> None:
    service, locations, root, project, _session = domain

    location = service.get_project_location(project)

    assert location.source == "project_root"
    assert location.root == root.resolve()
    assert location.resettable is False
    assert locations.rows == {}


def test_selected_subfolder_persists_as_project_relative_and_reset_removes_it(domain) -> None:
    service, locations, root, project, _session = domain
    selected = root / "screenshots"
    selected.mkdir()

    location = service.select_project_folder(project, selected)

    assert location.source == "override"
    assert location.location_kind == "project_relative"
    row = next(iter(locations.rows.values()))
    assert row["project_relative_path"] == "screenshots"
    assert row["canonical_root"] is None

    reset = service.reset_project_location(project)
    assert reset.source == "project_root"
    assert reset.root == root.resolve()
    assert locations.rows == {}


def test_external_selection_is_limited_grant_and_missing_override_never_falls_back(domain, tmp_path) -> None:
    service, _locations, root, project, _session = domain
    selected = tmp_path / "external-screens"
    selected.mkdir()
    location = service.select_project_folder(project, selected)
    assert location.location_kind == "external"
    selected.rmdir()

    missing = service.get_project_location(project)

    assert missing.source == "override"
    assert missing.availability == "unavailable"
    assert missing.root is None
    assert missing.stored_path != str(root)


def test_inventory_is_direct_supported_natural_order_and_uses_opaque_ids(domain) -> None:
    service, _locations, root, _project, session = domain
    _png(root / "shot10.png")
    _png(root / "shot2.PNG")
    (root / "vector.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    (root / "not-image.png").write_text("not actually png", encoding="utf-8")
    (root / "notes.txt").write_text("no", encoding="utf-8")
    child = root / "nested"
    child.mkdir()
    _png(child / "nested.png")

    _location, items = service.list_session_images(session)

    assert [item.name for item in items] == ["shot2.PNG", "shot10.png", "vector.svg"]
    assert all("/" not in item.image_id and "\\" not in item.image_id for item in items)
    content = service.resolve_session_image(session, items[0].image_id)
    assert content.data == (root / "shot2.PNG").read_bytes()
    assert content.media_type == "image/png"


def test_content_read_uses_inventory_index_and_revalidates_only_selected_file(domain, monkeypatch) -> None:
    service, _locations, root, _project, session = domain
    _png(root / "one.png", b"first")
    _png(root / "two.png", b"second")
    inventory_calls = 0
    original_inventory = service._inventory

    def counted_inventory(location):
        nonlocal inventory_calls
        inventory_calls += 1
        return original_inventory(location)

    monkeypatch.setattr(service, "_inventory", counted_inventory)
    _location, items = service.list_session_images(session)
    selected = next(item for item in items if item.name == "two.png")
    _png(root / "two.png", b"updated")

    content = service.resolve_session_image(session, selected.image_id)

    assert inventory_calls == 1
    assert content.data == (root / "two.png").read_bytes()


def test_browser_content_streams_from_one_validated_handle_and_closes_it(domain) -> None:
    service, _locations, root, _project, session = domain
    _png(root / "screen.png", b"streamed")
    _location, items = service.list_session_images(session)

    content = service.open_session_image(session, items[0].image_id)

    assert content.handle.closed is False
    assert b"".join(content.chunks(chunk_size=5)) == (root / "screen.png").read_bytes()
    assert content.handle.closed is True


def test_browser_content_rejects_a_stale_location_revision(domain) -> None:
    service, _locations, root, _project, session = domain
    _png(root / "screen.png")
    _location, items = service.list_session_images(session)

    with pytest.raises(ImageDockError) as error:
        service.open_session_image(
            session,
            items[0].image_id,
            expected_location_revision="0" * 64,
        )

    assert error.value.code == "image_location_changed"


def test_missing_id_does_not_rescan_a_warm_inventory(domain, monkeypatch) -> None:
    service, _locations, root, _project, session = domain
    _png(root / "one.png")
    inventory_calls = 0
    original_inventory = service._inventory

    def counted_inventory(location):
        nonlocal inventory_calls
        inventory_calls += 1
        return original_inventory(location)

    monkeypatch.setattr(service, "_inventory", counted_inventory)
    service.list_session_images(session)

    for image_id in ("missing-one", "missing-two"):
        with pytest.raises(ImageDockError) as error:
            service.resolve_session_image(session, image_id)
        assert error.value.code == "image_not_found"
    assert inventory_calls == 1


def test_inventory_rejects_too_many_items_without_returning_partial_results(domain, monkeypatch) -> None:
    import app.image_dock as image_dock

    service, _locations, root, _project, session = domain
    _png(root / "one.png")
    _png(root / "two.png")
    monkeypatch.setattr(image_dock, "MAX_IMAGE_ITEMS", 1)

    with pytest.raises(ImageDockError, match="more than 10,000") as error:
        service.list_session_images(session)
    assert error.value.code == "inventory_too_large"


def test_oversized_item_is_named_but_cannot_be_read(domain, monkeypatch) -> None:
    import app.image_dock as image_dock

    service, _locations, root, _project, session = domain
    _png(root / "large.png", b"large")
    monkeypatch.setattr(image_dock, "MAX_IMAGE_BYTES", 8)

    _location, items = service.list_session_images(session)

    assert items[0].readable is False
    with pytest.raises(ImageDockError) as error:
        service.resolve_session_image(session, items[0].image_id)
    assert error.value.code == "image_too_large"


def test_file_symlink_cannot_escape_selected_folder(domain, tmp_path) -> None:
    service, _locations, root, _project, session = domain
    outside = tmp_path / "outside.png"
    _png(outside)
    link = root / "escape.png"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("file symlinks are not available on this host")

    _location, items = service.list_session_images(session)
    assert items == []


def test_hard_link_cannot_turn_folder_grant_into_an_outside_file_read(domain, tmp_path) -> None:
    service, _locations, root, _project, session = domain
    outside = tmp_path / "outside.png"
    _png(outside)
    linked = root / "linked.png"
    try:
        linked.hardlink_to(outside)
    except OSError:
        pytest.skip("hard links are not available on this host")

    _location, items = service.list_session_images(session)
    linked_item = next(item for item in items if item.name == "linked.png")

    with pytest.raises(ImageDockError) as error:
        service.resolve_session_image(session, linked_item.image_id)
    assert error.value.code == "image_not_found"


def test_open_rejects_a_directory_replaced_after_grant(tmp_path: Path) -> None:
    granted = tmp_path / "granted"
    granted.mkdir()
    _png(granted / "screen.png", b"authorized")
    fingerprint = directory_fingerprint("host-a", granted)
    moved = tmp_path / "moved-grant"
    granted.rename(moved)
    granted.mkdir()
    _png(granted / "screen.png", b"replacement")

    with pytest.raises(ImageDockError) as error:
        _open_validated_image(
            granted,
            "screen.png",
            "image/png",
            host_key="host-a",
            expected_directory_fingerprint=fingerprint,
        )

    assert error.value.code == "folder_unavailable"


def test_stale_or_path_shaped_image_id_fails_closed(domain) -> None:
    service, _locations, _root, _project, session = domain

    for image_id in ("../secret.png", "C:\\secret.png", "missing"):
        with pytest.raises(ImageDockError) as error:
            service.resolve_session_image(session, image_id)
        assert error.value.code == "image_not_found"
