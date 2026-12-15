from __future__ import annotations

import importlib
import sys
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402


def _make_client():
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
    app_module.configure(cfg, session_token="library-project-test-token")
    conftest.mint_test_session(app_module)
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


def _library_path(organization: dict, project: dict, suffix: str = "assets") -> str:
    return (
        f"/api/o/{organization['public_id']}/projects/{project['project_public_id']}"
        f"/library/{suffix.lstrip('/')}"
    )


def _expires_at() -> datetime:
    return datetime.now(UTC) + timedelta(minutes=15)


def _object_key(filename: str) -> str:
    return f"library/test/{uuid.uuid4().hex}/{filename}"


def _reserve_ready_asset(
    app_module,
    *,
    organization_id: str,
    project_id: str,
    user_id: str,
    filename: str,
    mime_type: str = "application/octet-stream",
    expected_bytes: int = 64,
    source_type: str = "manual",
    source_chat_session_id: str | None = None,
    source_chat_session_hash: str | None = None,
    source_message_id: str | None = None,
    source_artifact_id: str | None = None,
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
        expires_at=_expires_at(),
        source_type=source_type,
        source_chat_session_id=source_chat_session_id,
        source_chat_session_hash=source_chat_session_hash,
        source_message_id=source_message_id,
        source_artifact_id=source_artifact_id,
    )
    asset = store.complete_upload(
        organization_id=organization_id,
        reservation_id=reservation["reservation_id"],
        byte_size=expected_bytes,
        checksum_sha256=None,
    )
    assert asset is not None
    return asset


def test_manual_file_is_bound_to_route_project_and_hidden_from_sibling():
    client, tmp, app_module = _make_client()
    try:
        organization, project, user = _active_scope(app_module)
        sibling = app_module.app.state.identity_store.create_project(
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            name="Sibling Library Project",
        )
        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="manual.pdf",
            mime_type="application/pdf",
            expected_bytes=256,
        )

        listed = client.get(
            _library_path(organization, project) + "?category=files",
            headers=_headers(),
        )
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        assert [item["id"] for item in items] == [asset["id"]]
        assert items[0]["project_id"] == project["project_public_id"]
        assert "organization_id" not in items[0]
        assert "bucket" not in items[0]
        assert "object_key" not in items[0]

        sibling_list = client.get(
            _library_path(organization, sibling),
            headers=_headers(),
        )
        assert sibling_list.status_code == 200, sibling_list.text
        assert sibling_list.json()["items"] == []

        old_unscoped_route = client.get(
            f"/api/o/{organization['public_id']}/library/assets",
            headers=_headers(),
        )
        assert old_unscoped_route.status_code == 404
    finally:
        client.close()
        tmp.cleanup()


def test_chat_artifact_must_use_the_source_chat_project():
    client, tmp, app_module = _make_client()
    try:
        organization, project, user = _active_scope(app_module)
        sibling = app_module.app.state.identity_store.create_project(
            organization_id=organization["id"],
            created_by_user_id=user["id"],
            name="Artifact Sibling",
        )
        identity = app_module.app.state.identity_store
        chat = identity.create_chat_session(
            organization_id=organization["id"],
            project_id=project["id"],
            created_by_user_id=user["id"],
            title="Generated artifacts chat",
            mode="scratch",
        )
        message = identity.append_message(
            chat_session_id=chat["id"],
            role="assistant",
            content="Generated a binary artifact",
            author_user_id=user["id"],
        )
        store = app_module.app.state.library_store

        with pytest.raises(ValueError, match="source chat session not found in project"):
            store.create_upload_reservation(
                reservation_id=uuid.uuid4(),
                organization_id=organization["id"],
                project_id=sibling["id"],
                created_by_user_id=user["id"],
                filename="wrong-project.bin",
                mime_type="application/octet-stream",
                expected_bytes=12,
                bucket="r2",
                object_key=_object_key("wrong-project.bin"),
                expires_at=_expires_at(),
                source_type="generated_artifact",
                source_chat_session_hash=chat["session_hash"],
                source_message_id=message["id"],
            )

        asset = _reserve_ready_asset(
            app_module,
            organization_id=organization["id"],
            project_id=project["id"],
            user_id=user["id"],
            filename="artifact.bin",
            expected_bytes=128,
            source_type="generated_artifact",
            source_chat_session_hash=chat["session_hash"],
            source_message_id=message["id"],
            source_artifact_id="runtime-artifact-hash",
        )
        artifacts = client.get(
            _library_path(organization, project) + "?category=artifacts",
            headers=_headers(),
        )
        assert artifacts.status_code == 200, artifacts.text
        item = artifacts.json()["items"][0]
        assert item["id"] == asset["id"]
        assert item["source_chat_session_hash"] == chat["session_hash"]
    finally:
        client.close()
        tmp.cleanup()


def test_source_chat_hash_and_message_must_match_within_project():
    client, tmp, app_module = _make_client()
    try:
        organization, project, user = _active_scope(app_module)
        identity = app_module.app.state.identity_store
        first = identity.create_chat_session(
            organization_id=organization["id"],
            project_id=project["id"],
            created_by_user_id=user["id"],
            title="First chat",
            mode="scratch",
        )
        second = identity.create_chat_session(
            organization_id=organization["id"],
            project_id=project["id"],
            created_by_user_id=user["id"],
            title="Second chat",
            mode="scratch",
        )
        second_message = identity.append_message(
            chat_session_id=second["id"],
            role="assistant",
            content="Different source",
            author_user_id=user["id"],
        )
        store = app_module.app.state.library_store

        with pytest.raises(ValueError, match="source chat session id and hash do not match"):
            store.create_upload_reservation(
                reservation_id=uuid.uuid4(),
                organization_id=organization["id"],
                project_id=project["id"],
                created_by_user_id=user["id"],
                filename="bad-hash.bin",
                mime_type="application/octet-stream",
                expected_bytes=12,
                bucket="r2",
                object_key=_object_key("bad-hash.bin"),
                expires_at=_expires_at(),
                source_type="chat_artifact",
                source_chat_session_id=first["id"],
                source_chat_session_hash=second["session_hash"],
            )

        with pytest.raises(
            ValueError,
            match="source message does not belong to source chat session",
        ):
            store.create_upload_reservation(
                reservation_id=uuid.uuid4(),
                organization_id=organization["id"],
                project_id=project["id"],
                created_by_user_id=user["id"],
                filename="bad-message.bin",
                mime_type="application/octet-stream",
                expected_bytes=12,
                bucket="r2",
                object_key=_object_key("bad-message.bin"),
                expires_at=_expires_at(),
                source_type="chat_artifact",
                source_chat_session_id=first["id"],
                source_message_id=second_message["id"],
            )
    finally:
        client.close()
        tmp.cleanup()


def test_library_route_rejects_invalid_category_and_unknown_project():
    client, tmp, app_module = _make_client()
    try:
        organization, project, _user = _active_scope(app_module)
        invalid_category = client.get(
            _library_path(organization, project) + "?category=not-real",
            headers=_headers(),
        )
        assert invalid_category.status_code == 400

        unknown_project = client.get(
            (
                f"/api/o/{organization['public_id']}/projects/unknown-project"
                "/library/assets"
            ),
            headers=_headers(),
        )
        assert unknown_project.status_code == 404
    finally:
        client.close()
        tmp.cleanup()
