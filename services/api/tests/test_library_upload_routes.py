from __future__ import annotations

import importlib
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402
from app.object_storage import StoredObjectStat, UploadTarget  # noqa: E402
from app.stores.library_db import MAX_LIBRARY_UPLOAD_BYTES  # noqa: E402


class LibraryRouteTestStorage:
    mode = "r2"
    bucket = "test-library-bucket"

    def __init__(self) -> None:
        self.objects: dict[str, StoredObjectStat] = {}
        self.deleted_keys: list[str] = []

    def build_key(self, *parts) -> str:
        return "/".join(str(part).strip("/") for part in parts if str(part).strip("/"))

    def upload_target(self, object_key: str, content_type: str) -> UploadTarget:
        return UploadTarget(
            url=f"https://object-storage.test/{object_key}",
            method="PUT",
            headers={"Content-Type": content_type},
            kind="r2-presigned-put",
        )

    def head_object(self, object_key: str) -> StoredObjectStat | None:
        return self.objects.get(object_key)

    def delete_object(self, object_key: str) -> None:
        self.deleted_keys.append(object_key)
        self.objects.pop(object_key, None)

    def download_url(self, object_key: str, filename: str) -> str:
        return f"https://object-storage.test/download/{object_key}?filename={filename}"

    def mark_uploaded(self, object_key: str, byte_size: int) -> None:
        self.objects[object_key] = StoredObjectStat(
            byte_size=byte_size,
            checksum_sha256=None,
        )


def _make_client(*, object_storage: LibraryRouteTestStorage | None = None):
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
    app_module.configure(cfg, session_token="library-upload-routes-test-token")
    conftest.mint_test_session(app_module)
    app_module.app.state.object_storage = object_storage

    client = TestClient(app_module.app)
    return client, tmp, app_module


def _headers() -> dict[str, str]:
    return conftest.session_headers()


def _active_scope(app_module):
    identity_store = app_module.app.state.identity_store
    session = identity_store.validate_session(conftest.TEST_SESSION_TOKEN)
    user = identity_store.get_user(session["user_id"])
    organization = identity_store.active_organization_for_session(session, user_id=user["id"])
    project = identity_store.get_project(
        organization_id=organization["id"],
        project_id=session["active_project_id"],
    )
    assert project is not None
    return organization, user, project


def _library_path(organization: dict, project: dict, suffix: str) -> str:
    return (
        f"/api/o/{organization['public_id']}/projects/{project['project_public_id']}"
        f"/library/{suffix.lstrip('/')}"
    )


def _reserve_payload(
    *,
    filename: str = "brief.pdf",
    mime_type: str = "application/pdf",
    expected_bytes: int = 128,
) -> dict:
    return {
        "filename": filename,
        "mime_type": mime_type,
        "expected_bytes": expected_bytes,
        "source_type": "manual",
        "source_chat_session_hash": None,
        "source_artifact_id": None,
    }


def test_upload_config_returns_backend_owned_limits():
    storage = LibraryRouteTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, _user, project = _active_scope(app_module)
        response = client.get(
            _library_path(organization, project, "uploads/config"),
            headers=_headers(),
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body == {
            "max_file_bytes": MAX_LIBRARY_UPLOAD_BYTES,
            "max_files_per_batch": 10,
            "presign_expires_seconds": 1800,
            "accepted_mime_types": [],
            "accepted_extensions": [],
            "storage_kind": "r2",
        }
    finally:
        client.close()
        tmp.cleanup()


def test_upload_config_fails_honestly_without_object_storage():
    client, tmp, app_module = _make_client(object_storage=None)
    try:
        organization, _user, project = _active_scope(app_module)
        response = client.get(
            _library_path(organization, project, "uploads/config"),
            headers=_headers(),
        )
        assert response.status_code == 503
        assert "local file object storage is disabled" in response.text
    finally:
        client.close()
        tmp.cleanup()


def test_reserve_complete_and_list_library_upload_with_project_scope():
    storage = LibraryRouteTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, user, _default_project = _active_scope(app_module)
        project = app_module.app.state.identity_store.create_project(
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            name="Library Upload Project",
        )
        reserve_response = client.post(
            _library_path(organization, project, "uploads"),
            json=_reserve_payload(expected_bytes=512),
            headers=_headers(),
        )
        assert reserve_response.status_code == 201, reserve_response.text
        reservation = reserve_response.json()
        assert reservation["status"] == "pending"
        assert reservation["project_id"] == project["project_public_id"]
        assert reservation["source_type"] == "manual"
        assert "source_chat_session_id" not in reservation
        assert reservation["upload"]["method"] == "PUT"

        missing_object_response = client.post(
            (
                _library_path(
                    organization,
                    project,
                    f"uploads/{reservation['reservation_id']}/complete",
                )
            ),
            json={"checksum_sha256": None},
            headers=_headers(),
        )
        assert missing_object_response.status_code == 400
        assert "uploaded object not found in storage" in missing_object_response.text

        object_key = reservation["upload"]["url"].removeprefix(
            "https://object-storage.test/"
        )
        assert object_key == (
            f"orgs/{organization['id']}/projects/{project['project_public_id']}"
            f"/files/{reservation['reservation_id']}/brief.pdf"
        )
        storage.mark_uploaded(object_key, byte_size=512)
        complete_response = client.post(
            (
                _library_path(
                    organization,
                    project,
                    f"uploads/{reservation['reservation_id']}/complete",
                )
            ),
            json={"checksum_sha256": None},
            headers=_headers(),
        )
        assert complete_response.status_code == 200, complete_response.text
        asset = complete_response.json()["asset"]
        assert asset["id"] == reservation["reservation_id"]
        assert asset["filename"] == "brief.pdf"
        assert asset["byte_size"] == 512
        assert asset["project_id"] == project["project_public_id"]
        assert asset["source_type"] == "manual"

        listed = client.get(
            (
                _library_path(organization, project, "assets")
                + "?category=files"
            ),
            headers=_headers(),
        )
        assert listed.status_code == 200, listed.text
        assert [item["id"] for item in listed.json()["items"]] == [asset["id"]]
        assert app_module.app.state.knowledge_base_store.list_knowledge_bases(
            organization_id=organization["id"]
        ) == []
    finally:
        client.close()
        tmp.cleanup()


def test_pending_legacy_reservation_completes_at_its_saved_key():
    storage = LibraryRouteTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, user, project = _active_scope(app_module)
        reservation_id = uuid4()
        object_key = (
            f"library/{organization['id']}/projects/{project['id']}/{reservation_id.hex}/brief.pdf"
        )
        app_module.app.state.library_store.create_upload_reservation(
            reservation_id=reservation_id,
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            filename="brief.pdf",
            mime_type="application/pdf",
            expected_bytes=128,
            bucket=storage.bucket,
            object_key=object_key,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            project_id=project["id"],
        )
        storage.mark_uploaded(object_key, byte_size=128)
        path = _library_path(organization, project, f"uploads/{reservation_id}/complete")
        completed = client.post(path, json={}, headers=_headers())
        assert completed.status_code == 200, completed.text
        assert client.post(path, json={}, headers=_headers()).json() == completed.json()
        asset_id = completed.json()["asset"]["id"]
        download = client.post(
            _library_path(organization, project, f"assets/{asset_id}/download-url"), headers=_headers(),
        )
        assert download.status_code == 200, download.text
        assert download.json()["download_url"] == storage.download_url(object_key, "brief.pdf")
    finally:
        client.close()
        tmp.cleanup()


def test_cancel_upload_marks_reservation_and_deletes_object():
    storage = LibraryRouteTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, _user, project = _active_scope(app_module)
        reserve_response = client.post(
            _library_path(organization, project, "uploads"),
            json=_reserve_payload(filename="cancel-me.txt", mime_type="text/plain"),
            headers=_headers(),
        )
        assert reserve_response.status_code == 201, reserve_response.text
        reservation = reserve_response.json()
        object_key = reservation["upload"]["url"].removeprefix(
            "https://object-storage.test/"
        )
        storage.mark_uploaded(object_key, byte_size=128)

        cancel_response = client.delete(
            (
                _library_path(
                    organization,
                    project,
                    f"uploads/{reservation['reservation_id']}",
                )
            ),
            headers=_headers(),
        )
        assert cancel_response.status_code == 200, cancel_response.text
        assert cancel_response.json()["status"] == "cancelled"
        assert storage.deleted_keys == [object_key]

        complete_response = client.post(
            (
                _library_path(
                    organization,
                    project,
                    f"uploads/{reservation['reservation_id']}/complete",
                )
            ),
            json={"checksum_sha256": None},
            headers=_headers(),
        )
        assert complete_response.status_code == 400
        assert "uploaded object not found in storage" in complete_response.text
    finally:
        client.close()
        tmp.cleanup()


def test_reserve_rejects_oversize_file_from_backend_limit():
    storage = LibraryRouteTestStorage()
    client, tmp, app_module = _make_client(object_storage=storage)
    try:
        organization, _user, project = _active_scope(app_module)
        response = client.post(
            _library_path(organization, project, "uploads"),
            json=_reserve_payload(expected_bytes=MAX_LIBRARY_UPLOAD_BYTES + 1),
            headers=_headers(),
        )
        assert response.status_code == 400
        assert f"file exceeds the {MAX_LIBRARY_UPLOAD_BYTES} byte limit" in response.text
    finally:
        client.close()
        tmp.cleanup()
