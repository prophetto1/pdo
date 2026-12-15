from __future__ import annotations

import io
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.local_runtime import require_local_runtime_session
from app.auth.tenancy import ProjectContext, resolve_project_context
from app.host_folder_picker import FolderPickCancelled
from app.image_dock import (
    ImageContent,
    ImageDockError,
    ImageItem,
    ImageLocation,
    ImageStreamContent,
)
from app.routes import image_dock as image_routes
from app.session_scope import SessionScope, resolve_session_scope


class _IdentityStore:
    def get_user(self, user_id: str):
        if user_id == "user-1":
            return {
                "id": user_id,
                "email_normalized": "operator@example.com",
                "status": "active",
            }
        return None

    def is_platform_operator_granted(self, user_id: str) -> bool:
        return user_id == "user-1"


class _WatchService:
    def __init__(self) -> None:
        self.scopes: list[str] = []

    async def notify_location_changed(self, scope_key: str) -> None:
        self.scopes.append(scope_key)


class _ImageService:
    def __init__(self, root: Path, image_path: Path) -> None:
        self.root = root
        self.image_path = image_path
        self.selection_calls: list[str] = []
        self.reset_calls = 0
        self.session_scopes: list[SessionScope] = []
        self.content_media_type = "image/png"
        self.location = self._location(source="project_root", resettable=False)

    def _location(self, *, source: str, resettable: bool) -> ImageLocation:
        return ImageLocation(
            organization_id="organization-internal",
            project_id="project-internal",
            host_key="host-1",
            source=source,
            location_kind="external" if resettable else "project_relative",
            availability="available",
            display_name=self.root.name,
            stored_path=str(self.root),
            root=self.root,
            resettable=resettable,
            location_id="location-1" if resettable else None,
            directory_fingerprint="fingerprint-1",
        )

    def _item(self) -> ImageItem:
        return ImageItem(
            image_id="opaque-image-id",
            name=self.image_path.name,
            media_type="image/png",
            byte_size=self.image_path.stat().st_size,
            modified_at=self.image_path.stat().st_mtime,
            readable=True,
            path=self.image_path,
        )

    def get_project_location(self, _ctx: ProjectContext) -> ImageLocation:
        return self.location

    def select_project_folder(self, _ctx: ProjectContext, selected_path: str) -> ImageLocation:
        self.selection_calls.append(str(selected_path))
        self.location = self._location(source="override", resettable=True)
        return self.location

    def reset_project_location(self, _ctx: ProjectContext) -> ImageLocation:
        self.reset_calls += 1
        self.location = self._location(source="project_root", resettable=False)
        return self.location

    def list_session_images(self, scope: SessionScope):
        self.session_scopes.append(scope)
        return self.location, [self._item()]

    def resolve_session_image(self, scope: SessionScope, image_id: str) -> ImageContent:
        self.session_scopes.append(scope)
        assert image_id == "opaque-image-id"
        item = self._item()
        return ImageContent(
            image_id=item.image_id,
            name=item.name,
            media_type=self.content_media_type,
            mcp_format="svg+xml" if self.content_media_type == "image/svg+xml" else "png",
            byte_size=item.byte_size,
            data=item.path.read_bytes(),
        )

    def open_session_image(
        self,
        scope: SessionScope,
        image_id: str,
        *,
        expected_location_revision: str | None = None,
    ) -> ImageStreamContent:
        assert image_id == "opaque-image-id"
        if expected_location_revision != self.location.public_revision:
            raise ImageDockError(
                "image_location_changed",
                "The Image location changed. Refresh the inventory and try again.",
                status=409,
            )
        self.session_scopes.append(scope)
        item = self._item()
        data = item.path.read_bytes()
        return ImageStreamContent(
            image_id=item.image_id,
            name=item.name,
            media_type=self.content_media_type,
            byte_size=len(data),
            handle=io.BytesIO(data),
        )


def _project_context() -> ProjectContext:
    return ProjectContext(
        user_id="user-1",
        organization_id="organization-internal",
        organization_public_id="organization-public",
        organization_membership_id="organization-membership-1",
        organization_membership_role="owner",
        project_id="project-internal",
        project_public_id="project-public",
        project_membership_id="project-membership-1",
        project_membership_role="owner",
    )


def _session_scope() -> SessionScope:
    return SessionScope(
        user_id="user-1",
        organization_id="organization-internal",
        organization_public_id="organization-public",
        membership_role="owner",
        project_id="project-internal",
        project_public_id="project-public",
        project_membership_role="owner",
        chat_session_id="77777777-7777-4777-8777-777777777777",
        session_hash="session-public",
    )


def _client(tmp_path: Path):
    root = tmp_path / "project"
    root.mkdir()
    image_path = root / "screen.png"
    image_bytes = b"\x89PNG\r\n\x1a\nroute-content"
    image_path.write_bytes(image_bytes)
    service = _ImageService(root, image_path)
    watch = _WatchService()
    app = FastAPI()
    app.include_router(image_routes.router)
    app.state.identity_store = _IdentityStore()
    app.state.image_dock_service = service
    app.state.image_watch_service = watch
    app.state.pdo_config = {}
    app.dependency_overrides[resolve_project_context] = _project_context
    app.dependency_overrides[resolve_session_scope] = _session_scope
    app.dependency_overrides[require_local_runtime_session] = lambda: {"user_id": "user-1"}
    return TestClient(app), service, watch, image_bytes


PROJECT_PATH = "/api/o/organization-public/projects/project-public/dock-locations/image"
SESSION_ITEMS_PATH = (
    "/api/o/organization-public/projects/project-public/sessions/session-public/image/items"
)


def test_project_location_defaults_immediately_to_repository_root(tmp_path: Path) -> None:
    client, _service, _watch, _image_bytes = _client(tmp_path)

    response = client.get(PROJECT_PATH)

    assert response.status_code == 200
    payload = response.json()
    assert payload["source"] == "project_root"
    assert payload["availability"] == "available"
    assert payload["display_path"].endswith("project")
    assert payload["resettable"] is False


def test_picker_cancel_is_non_mutating(tmp_path: Path, monkeypatch) -> None:
    client, service, watch, _image_bytes = _client(tmp_path)

    def cancel_picker(**_kwargs):
        raise FolderPickCancelled("cancelled")

    monkeypatch.setattr(image_routes, "pick_host_folder", cancel_picker)
    response = client.post(f"{PROJECT_PATH}/pick")

    assert response.status_code == 200
    assert response.json()["cancelled"] is True
    assert service.selection_calls == []
    assert watch.scopes == []


def test_picker_and_reset_mutate_exact_location_and_emit_scope_event(
    tmp_path: Path,
    monkeypatch,
) -> None:
    client, service, watch, _image_bytes = _client(tmp_path)
    selected = tmp_path / "selected"
    selected.mkdir()
    picker_calls = []

    def pick_folder(**kwargs):
        picker_calls.append(kwargs)
        return str(selected)

    monkeypatch.setattr(image_routes, "pick_host_folder", pick_folder)

    pick_response = client.post(f"{PROJECT_PATH}/pick")
    reset_response = client.delete(PROJECT_PATH)

    assert pick_response.status_code == 200
    assert pick_response.json()["cancelled"] is False
    assert pick_response.json()["location"]["source"] == "override"
    assert service.selection_calls == [str(selected)]
    assert picker_calls == [{
        "title": "Select Image dock folder",
        "initial_directory": service.root,
    }]
    assert reset_response.status_code == 200
    assert reset_response.json()["source"] == "project_root"
    assert service.reset_calls == 1
    assert watch.scopes == [
        "organization-internal:project-internal:host-1:image",
        "organization-internal:project-internal:host-1:image",
    ]


def test_session_inventory_hides_host_path_and_content_returns_real_bytes(tmp_path: Path) -> None:
    client, service, _watch, image_bytes = _client(tmp_path)

    inventory_response = client.get(SESSION_ITEMS_PATH)
    content_response = client.get(
        f"{SESSION_ITEMS_PATH}/opaque-image-id/content"
        f"?location_revision={service.location.public_revision}"
    )

    assert inventory_response.status_code == 200
    payload = inventory_response.json()
    assert payload["location"]["display_path"] is None
    assert payload["items"][0]["image_id"] == "opaque-image-id"
    assert content_response.status_code == 200
    assert content_response.content == image_bytes
    assert content_response.headers["content-type"] == "image/png"
    assert content_response.headers["cache-control"] == "no-store"
    assert content_response.headers["x-content-type-options"] == "nosniff"
    assert content_response.headers["content-disposition"].startswith("inline;")
    assert content_response.headers["content-length"] == str(len(image_bytes))
    assert all(scope.project_id == "project-internal" for scope in service.session_scopes)


def test_svg_content_is_sandboxed_and_picker_has_no_raw_path_body_contract(
    tmp_path: Path,
    monkeypatch,
) -> None:
    client, service, _watch, _image_bytes = _client(tmp_path)
    service.content_media_type = "image/svg+xml"
    selected = tmp_path / "trusted-picker-result"
    selected.mkdir()
    monkeypatch.setattr(image_routes, "pick_host_folder", lambda **_kwargs: str(selected))

    content_response = client.get(
        f"{SESSION_ITEMS_PATH}/opaque-image-id/content"
        f"?location_revision={service.location.public_revision}"
    )
    pick_response = client.post(
        f"{PROJECT_PATH}/pick",
        json={"path": str(tmp_path / "caller-controlled")},
    )

    assert content_response.status_code == 200
    assert content_response.headers["content-type"] == "image/svg+xml"
    assert content_response.headers["content-security-policy"].startswith("sandbox;")
    assert pick_response.status_code == 200
    assert service.selection_calls == [str(selected)]
    openapi = client.get("/openapi.json").json()
    contract_path = (
        "/api/o/{organization_public_id}/projects/{project_public_id}"
        "/dock-locations/image/pick"
    )
    assert "requestBody" not in openapi["paths"][contract_path]["post"]


def test_content_requires_the_current_host_bound_location_revision(tmp_path: Path) -> None:
    client, service, _watch, _image_bytes = _client(tmp_path)
    content_path = f"{SESSION_ITEMS_PATH}/opaque-image-id/content"

    assert client.get(content_path).status_code == 422
    stale_response = client.get(f"{content_path}?location_revision={'0' * 64}")

    assert stale_response.status_code == 409
    assert stale_response.json()["detail"]["code"] == "image_location_changed"
    assert service.session_scopes == []
