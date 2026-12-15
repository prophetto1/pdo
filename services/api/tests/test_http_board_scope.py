"""Phase 3: board HTTP endpoints enforce workspace-session scope."""

from __future__ import annotations

import importlib

import conftest
from fastapi.testclient import TestClient

from app.auth.session_transport import SESSION_COOKIE_NAME
from tests.postgres_support import postgres_database_config


def _configured_client(tmp_path, postgres_db):
    from app import main as app_module
    from app.stores.identity_db import SqlAlchemyIdentityStore

    app_module = importlib.reload(app_module)
    app_module.configure(
        {
            "server": {"port": 8840, "data_dir": str(tmp_path)},
            **postgres_database_config(),
            "agents": {},
            "routing": {"default": "none", "max_agent_hops": 4},
            "images": {"upload_dir": str(tmp_path / "uploads"), "max_size_mb": 10},
            "mcp": {"http_port": 8841, "sse_port": 8842},
        },
        session_token="board-scope-http-test",
    )
    identity = SqlAlchemyIdentityStore(postgres_db)
    app_module.app.state.identity_store = identity
    conftest.mint_test_session(app_module)
    return (
        TestClient(app_module.app),
        conftest.session_headers(),
        conftest.board_scope_params(),
        identity,
    )


def test_locked_http_isolates_chat_sessions(tmp_path, postgres_db):
    client, headers, scope_a, identity = _configured_client(tmp_path, postgres_db)
    try:
        user = identity.find_user_by_email("owner@local.pdo")
        workspace = identity.list_organizations_for_user(user["id"])[0]
        project = identity.list_projects(organization_id=workspace["id"])[0]
        session_b = identity.create_chat_session(
            organization_id=workspace["id"],
            created_by_user_id=user["id"],
            project_id=project["id"],
            title="Session B",
            mode="scratch",
        )
        scope_b = {
            "organization_public_id": workspace["public_id"],
            "project_public_id": scope_a["project_public_id"],
            "session_hash": session_b["session_hash"],
        }

        created_a = client.post(
            "/api/locked",
            headers=headers,
            params=scope_a,
            json={"text": "Hold A", "sender": "user"},
        )
        assert created_a.status_code == 200
        locked_id = created_a.json()["id"]

        listed_b = client.get("/api/locked", headers=headers, params=scope_b)
        assert listed_b.status_code == 200
        assert listed_b.json() == []

        missing = client.get(f"/api/locked/{locked_id}", headers=headers, params=scope_b)
        assert missing.status_code == 404 or missing.status_code == 405

        listed_a = client.get("/api/locked", headers=headers, params=scope_a)
        assert [item["id"] for item in listed_a.json()] == [locked_id]
    finally:
        client.close()


def test_jobs_http_requires_scope_params(tmp_path, postgres_db):
    client, headers, scope, _identity = _configured_client(tmp_path, postgres_db)
    try:
        missing_scope = client.get("/api/jobs", headers=headers)
        assert missing_scope.status_code == 400

        ok = client.get("/api/jobs", headers=headers, params=scope)
        assert ok.status_code == 200
        assert ok.json() == []
    finally:
        client.close()


def test_board_http_accepts_browser_session_cookie(tmp_path, postgres_db):
    client, _headers, scope, _identity = _configured_client(tmp_path, postgres_db)
    try:
        client.cookies.set(SESSION_COOKIE_NAME, conftest.TEST_SESSION_TOKEN)
        response = client.get("/api/jobs", params=scope)

        assert response.status_code == 200
        assert response.json() == []
    finally:
        client.close()


def test_board_http_accepts_legacy_prefixed_scope_params(tmp_path, postgres_db):
    client, headers, scope, _identity = _configured_client(tmp_path, postgres_db)
    try:
        legacy_scope = {
            "organization_public_id": f"wsp_{scope['organization_public_id']}",
            "project_public_id": scope["project_public_id"],
            "session_hash": f"sess_{scope['session_hash']}",
        }

        response = client.get("/api/jobs", headers=headers, params=legacy_scope)

        assert response.status_code == 200
        assert response.json() == []
    finally:
        client.close()
