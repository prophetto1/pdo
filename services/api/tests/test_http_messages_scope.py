"""User HTTP message/pin scope tests (ADR-001 Phase 1 Task 5)."""

from __future__ import annotations

import importlib
import tempfile

from fastapi.testclient import TestClient

import conftest
from tests.postgres_support import require_test_database_url


def _configured_app(postgres_db):
    from app import main as app_module
    from app.stores.identity_db import SqlAlchemyIdentityStore

    app_module = importlib.reload(app_module)
    tmp = tempfile.TemporaryDirectory()
    database_url = require_test_database_url()
    app_module.configure(
        {
            "server": {
                "port": 8840,
                "data_dir": tmp.name,
                "remote_agent_token": "remote-test-token",
            },
            "database": {"mode": "postgres", "url": database_url},
            "agents": {},
            "routing": {"default": "none", "max_agent_hops": 4},
            "images": {"upload_dir": f"{tmp.name}/uploads", "max_size_mb": 10},
            "mcp": {"http_port": 8841, "sse_port": 8842},
        },
        session_token="http-messages-scope-test",
    )
    app_module.app.state.identity_store = SqlAlchemyIdentityStore(postgres_db)
    conftest.mint_test_session(app_module)
    return app_module, tmp


def test_get_messages_requires_scope_params(postgres_db):
    app_module, tmp = _configured_app(postgres_db)
    try:
        with TestClient(app_module.app) as client:
            response = client.get(
                "/api/messages",
                headers=conftest.session_headers(),
            )
            assert response.status_code == 400
    finally:
        tmp.cleanup()


def test_get_pins_requires_scope_params(postgres_db):
    app_module, tmp = _configured_app(postgres_db)
    try:
        with TestClient(app_module.app) as client:
            response = client.get(
                "/api/pins",
                headers=conftest.session_headers(),
            )
            assert response.status_code == 400
    finally:
        tmp.cleanup()


def test_messages_isolated_between_sessions_via_http(postgres_db):
    from app.stores.identity_db import SqlAlchemyIdentityStore

    app_module, tmp = _configured_app(postgres_db)
    try:
        identity = app_module.app.state.identity_store
        assert isinstance(identity, SqlAlchemyIdentityStore)
        scope_a = conftest.board_scope_params()
        workspace = identity.get_organization_by_public_id(scope_a["organization_public_id"])
        assert workspace is not None
        chat_a = identity.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=scope_a["session_hash"],
        )
        assert chat_a is not None
        session_b = identity.create_chat_session(
            organization_id=workspace["id"],
            created_by_user_id=chat_a["created_by_user_id"],
            project_id=chat_a["project_id"],
            title="Other",
            mode="scratch",
        )
        store = app_module.store
        assert store is not None
        store.add(chat_a["id"], "user", "visible in A only")
        store.add(session_b["id"], "user", "visible in B only")

        with TestClient(app_module.app) as client:
            response_a = client.get(
                "/api/messages",
                params={**scope_a, "limit": 50},
                headers=conftest.session_headers(),
            )
            assert response_a.status_code == 200
            texts_a = [m["text"] for m in response_a.json()]
            assert "visible in A only" in texts_a
            assert "visible in B only" not in texts_a

            response_b = client.get(
                "/api/messages",
                params={
                    "organization_public_id": scope_a["organization_public_id"],
                    "project_public_id": scope_a["project_public_id"],
                    "session_hash": session_b["session_hash"],
                    "limit": 50,
                },
                headers=conftest.session_headers(),
            )
            assert response_b.status_code == 200
            texts_b = [m["text"] for m in response_b.json()]
            assert "visible in B only" in texts_b
            assert "visible in A only" not in texts_b
    finally:
        tmp.cleanup()


def test_pin_crud_scoped_to_session(postgres_db):
    app_module, tmp = _configured_app(postgres_db)
    try:
        scope = conftest.board_scope_params()
        store = app_module.store
        assert store is not None
        chat_session = app_module.app.state.identity_store.get_chat_session_by_hash(
            organization_id=app_module.app.state.identity_store.get_organization_by_public_id(
                scope["organization_public_id"]
            )["id"],
            session_hash=scope["session_hash"],
        )
        msg = store.add(chat_session["id"], "user", "pin target")

        with TestClient(app_module.app) as client:
            empty = client.get(
                "/api/pins",
                params=scope,
                headers=conftest.session_headers(),
            )
            assert empty.status_code == 200
            assert empty.json() == []

            created = client.post(
                "/api/pins",
                params=scope,
                json={"message_id": msg["id"]},
                headers=conftest.session_headers(),
            )
            assert created.status_code == 200
            assert created.json()["status"] == "todo"

            listed = client.get(
                "/api/pins",
                params=scope,
                headers=conftest.session_headers(),
            )
            assert listed.status_code == 200
            assert len(listed.json()) == 1
            assert listed.json()[0]["message_id"] == msg["id"]
    finally:
        tmp.cleanup()
