"""Project-authorized Library asset content GET (P1 read-only reader)."""

from __future__ import annotations

import importlib
import sys
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402
from app.object_storage import StoredObjectStat  # noqa: E402
from app.stores.library_db import MAX_LIBRARY_UPLOAD_BYTES  # noqa: E402


class LibraryContentTestStorage:
    mode = "r2"
    bucket = "test-library-bucket"

    def __init__(self) -> None:
        self.objects: dict[str, StoredObjectStat] = {}
        self.contents: dict[str, bytes] = {}
        self.head_calls: list[str] = []
        self.read_calls: list[tuple[str, int]] = []
        self.force_overflow = False

    def head_object(self, object_key: str) -> StoredObjectStat | None:
        self.head_calls.append(object_key)
        return self.objects.get(object_key)

    def read_object_bounded(self, object_key: str, max_bytes: int) -> bytes | None:
        self.read_calls.append((object_key, max_bytes))
        if self.force_overflow:
            raise OverflowError("object exceeds byte limit")
        data = self.contents.get(object_key)
        if data is None:
            return None
        if len(data) > max_bytes:
            raise OverflowError("object exceeds byte limit")
        return data

    def mark(self, object_key: str, data: bytes) -> None:
        self.contents[object_key] = data
        self.objects[object_key] = StoredObjectStat(
            byte_size=len(data),
            checksum_sha256=None,
        )

    def mark_head_only(self, object_key: str, byte_size: int) -> None:
        self.objects[object_key] = StoredObjectStat(
            byte_size=byte_size,
            checksum_sha256=None,
        )


def _make_client(*, object_storage: LibraryContentTestStorage | None = None):
    from app import main as app_module
    from tests.postgres_support import require_test_database_url

    app_module = importlib.reload(app_module)
    tmp = tempfile.TemporaryDirectory()
    data_dir = Path(tmp.name)
    cfg = {
        "server": {
            "port": 8840,
            "data_dir": str(data_dir),
            "remote_agent_token": "remote-test-token",
        },
        "database": {"mode": "postgres", "url": require_test_database_url()},
        "frontend": {"dev_host": "127.0.0.1", "dev_port": 8800},
        "agents": {},
        "routing": {"default": "none", "max_agent_hops": 4},
        "images": {"upload_dir": str(data_dir / "uploads"), "max_size_mb": 10},
        "mcp": {"http_port": 8841, "sse_port": 8842},
    }
    app_module.configure(cfg, session_token="library-content-routes-test-token")
    conftest.mint_test_session(app_module)
    app_module.app.state.object_storage = object_storage
    return TestClient(app_module.app), tmp, app_module


def _headers() -> dict[str, str]:
    return conftest.session_headers()


def _active_scope(app_module):
    identity = app_module.app.state.identity_store
    session = identity.validate_session(conftest.TEST_SESSION_TOKEN)
    user = identity.get_user(session["user_id"])
    organization = identity.active_organization_for_session(session, user_id=user["id"])
    project = identity.get_project(
        organization_id=organization["id"],
        project_id=session["active_project_id"],
    )
    assert project is not None
    return organization, project, user


def _library_path(organization: dict, project: dict, suffix: str) -> str:
    return (
        f"/api/o/{organization['public_id']}/projects/{project['project_public_id']}"
        f"/library/{suffix.lstrip('/')}"
    )


def _content_path(organization: dict, project: dict, asset_id: str) -> str:
    return _library_path(organization, project, f"assets/{asset_id}/content")


def _object_key(filename: str) -> str:
    return f"library/test/{uuid.uuid4().hex}/{filename}"


def _reserve_ready_asset(
    app_module,
    *,
    organization_id: str,
    project_id: str,
    user_id: str,
    filename: str,
    mime_type: str,
    expected_bytes: int,
    storage: LibraryContentTestStorage,
    data: bytes,
):
    store = app_module.app.state.library_store
    reservation = store.create_upload_reservation(
        reservation_id=uuid.uuid4(),
        organization_id=organization_id,
        project_id=project_id,
        created_by_user_id=user_id,
        filename=filename,
        mime_type=mime_type,
        expected_bytes=expected_bytes,
        bucket="r2",
        object_key=_object_key(filename),
        expires_at=datetime.now(UTC) + timedelta(minutes=15),
        source_type="manual",
    )
    asset = store.complete_upload(
        organization_id=organization_id,
        reservation_id=reservation["reservation_id"],
        byte_size=expected_bytes,
        checksum_sha256=None,
    )
    assert asset is not None
    storage.mark(asset["object_key"], data)
    return asset


def _viewer_headers(identity, organization: dict, project: dict) -> dict[str, str]:
    viewer = identity.create_user(
        email=f"viewer-{uuid.uuid4().hex[:8]}@example.test",
        display_name="Viewer",
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=viewer["id"],
        role="member",
    )
    identity.ensure_project_membership(
        organization_id=organization["id"],
        project_id=project["id"],
        user_id=viewer["id"],
        role="viewer",
    )
    issued = identity.issue_session(
        user_id=viewer["id"],
        active_organization_id=organization["id"],
        active_project_id=project["id"],
    )
    return conftest.session_headers(issued["token"])


def test_reader_gets_exact_bytes_and_safe_headers():
    storage = LibraryContentTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, project, user = _active_scope(app_module)
        body = b"# Launch checklist\n\n- [x] Review\n"
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="gfm.md",
            mime_type="text/markdown",
            expected_bytes=len(body),
            storage=storage,
            data=body,
        )
        response = client.get(
            _content_path(organization, project, asset["id"]),
            headers=_headers(),
        )
        assert response.status_code == 200, response.text
        assert response.content == body
        headers = {key.lower(): value for key, value in response.headers.items()}
        assert headers["content-type"].split(";")[0] == "text/markdown"
        assert headers["content-disposition"].startswith("attachment;")
        assert 'filename="gfm.md"' in headers["content-disposition"]
        assert headers["content-length"] == str(len(body))
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["cache-control"] == "private, no-store"
        assert storage.read_calls == [(asset["object_key"], MAX_LIBRARY_UPLOAD_BYTES)]
    finally:
        tmp.cleanup()


def test_project_viewer_can_read_asset_bytes():
    storage = LibraryContentTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, project, user = _active_scope(app_module)
        body = b"plain text body"
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="notes.txt",
            mime_type="text/plain",
            expected_bytes=len(body),
            storage=storage,
            data=body,
        )
        viewer_headers = _viewer_headers(
            app_module.app.state.identity_store,
            organization,
            project,
        )
        response = client.get(
            _content_path(organization, project, asset["id"]),
            headers=viewer_headers,
        )
        assert response.status_code == 200, response.text
        assert response.content == body
        assert response.headers["cache-control"] == "private, no-store"
    finally:
        tmp.cleanup()


def test_unauthenticated_request_is_refused_without_storage_access():
    storage = LibraryContentTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, project, user = _active_scope(app_module)
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="gfm.md",
            mime_type="text/markdown",
            expected_bytes=4,
            storage=storage,
            data=b"# a\n",
        )
        response = client.get(_content_path(organization, project, asset["id"]))
        assert response.status_code == 401
        assert storage.head_calls == []
        assert storage.read_calls == []
    finally:
        tmp.cleanup()


def test_wrong_project_invalid_id_and_unknown_id_are_non_enumerating_404s():
    storage = LibraryContentTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, project, user = _active_scope(app_module)
        identity = app_module.app.state.identity_store
        sibling = identity.create_project(
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            name="Sibling Project",
        )
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="gfm.md",
            mime_type="text/markdown",
            expected_bytes=4,
            storage=storage,
            data=b"# a\n",
        )

        wrong_project = client.get(
            _content_path(organization, sibling, asset["id"]),
            headers=_headers(),
        )
        invalid_id = client.get(
            _content_path(organization, project, "not-a-uuid"),
            headers=_headers(),
        )
        unknown_id = client.get(
            _content_path(organization, project, str(uuid.uuid4())),
            headers=_headers(),
        )
        for response in (wrong_project, invalid_id, unknown_id):
            assert response.status_code == 404, response.text
            assert response.json() == {"detail": "library asset not found"}
        assert storage.head_calls == []
        assert storage.read_calls == []
    finally:
        tmp.cleanup()


def test_head_size_mismatch_returns_409_before_body_read():
    storage = LibraryContentTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, project, user = _active_scope(app_module)
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="gfm.md",
            mime_type="text/markdown",
            expected_bytes=4,
            storage=storage,
            data=b"# a\n",
        )
        storage.mark_head_only(asset["object_key"], 99)
        response = client.get(
            _content_path(organization, project, asset["id"]),
            headers=_headers(),
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "library asset size does not match stored metadata"
        assert storage.read_calls == []
    finally:
        tmp.cleanup()


def test_actual_body_read_cap_rejects_object_that_grew_after_head(monkeypatch):
    from app.routes import library as library_routes

    storage = LibraryContentTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, project, user = _active_scope(app_module)
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="gfm.md",
            mime_type="text/markdown",
            expected_bytes=4,
            storage=storage,
            data=b"# a\n",
        )
        # Article cap is small; HEAD still reports the matching recorded size,
        # but the actual body is larger than the cap at read time.
        monkeypatch.setattr(library_routes, "MAX_LIBRARY_CONTENT_BYTES", 8)
        storage.contents[asset["object_key"]] = b"# a much larger body\n"
        response = client.get(
            _content_path(organization, project, asset["id"]),
            headers=_headers(),
        )
        assert response.status_code == 413
        assert response.json()["detail"] == "library asset content is too large to read"
        assert len(storage.read_calls) == 1
    finally:
        tmp.cleanup()


def test_actual_body_length_mismatch_returns_409(monkeypatch):
    storage = LibraryContentTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, project, user = _active_scope(app_module)
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="gfm.md",
            mime_type="text/markdown",
            expected_bytes=4,
            storage=storage,
            data=b"# a\n",
        )
        # HEAD matches the recorded size, but the body shrank by one byte.
        storage.contents[asset["object_key"]] = b"# a"
        response = client.get(
            _content_path(organization, project, asset["id"]),
            headers=_headers(),
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "library asset size does not match stored metadata"
        assert len(storage.read_calls) == 1
    finally:
        tmp.cleanup()


def test_oversize_recorded_size_rejected_before_storage_access(monkeypatch):
    from app.routes import library as library_routes

    storage = LibraryContentTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, project, user = _active_scope(app_module)
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="gfm.md",
            mime_type="text/markdown",
            expected_bytes=64,
            storage=storage,
            data=b"x" * 64,
        )
        monkeypatch.setattr(library_routes, "MAX_LIBRARY_CONTENT_BYTES", 16)
        response = client.get(
            _content_path(organization, project, asset["id"]),
            headers=_headers(),
        )
        assert response.status_code == 413
        assert storage.head_calls == []
        assert storage.read_calls == []
    finally:
        tmp.cleanup()


def test_active_content_mime_is_served_as_attachment_octet_stream():
    storage = LibraryContentTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, project, user = _active_scope(app_module)
        html = b"<!doctype html><script>alert(1)</script>"
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="page.html",
            mime_type="text/html",
            expected_bytes=len(html),
            storage=storage,
            data=html,
        )
        response = client.get(
            _content_path(organization, project, asset["id"]),
            headers=_headers(),
        )
        assert response.status_code == 200
        assert response.headers["content-type"].split(";")[0] == "application/octet-stream"
        assert response.headers["content-disposition"].startswith("attachment;")
        assert response.headers["x-content-type-options"] == "nosniff"
    finally:
        tmp.cleanup()


def test_raster_image_is_inline_with_allowlisted_type():
    storage = LibraryContentTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, project, user = _active_scope(app_module)
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="pixel.png",
            mime_type="image/png",
            expected_bytes=len(png),
            storage=storage,
            data=png,
        )
        response = client.get(
            _content_path(organization, project, asset["id"]),
            headers=_headers(),
        )
        assert response.status_code == 200
        assert response.content == png
        assert response.headers["content-type"].split(";")[0] == "image/png"
        assert response.headers["content-disposition"].startswith("inline;")
        assert response.headers["x-content-type-options"] == "nosniff"
    finally:
        tmp.cleanup()
