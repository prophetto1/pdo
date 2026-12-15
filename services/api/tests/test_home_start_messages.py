"""Home Start initial message writes through scoped message store (Task 10b)."""

from __future__ import annotations

import importlib
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conftest  # noqa: E402


def _configured_client(postgres_db):
    from app import main as app_module
    from app.stores.identity_db import SqlAlchemyIdentityStore
    from fastapi.testclient import TestClient

    from tests.postgres_support import require_test_database_url

    app_module = importlib.reload(app_module)
    tmp = tempfile.TemporaryDirectory()
    app_module.configure(
        {
            "server": {
                "port": 8840,
                "data_dir": tmp.name,
                "remote_agent_token": "remote-test-token",
            },
            "database": {"mode": "postgres", "url": require_test_database_url()},
            "agents": {},
            "routing": {"default": "none", "max_agent_hops": 4},
            "images": {"upload_dir": f"{tmp.name}/uploads", "max_size_mb": 10},
            "mcp": {"http_port": 8841, "sse_port": 8842},
        },
        session_token="home-start-messages-test",
    )
    app_module.app.state.identity_store = SqlAlchemyIdentityStore(postgres_db)
    conftest.mint_test_session(app_module)
    return app_module, TestClient(app_module.app), tmp


def test_create_conversation_writes_initial_message_to_message_store(postgres_db):
    app_module, client, tmp = _configured_client(postgres_db)
    try:
        response = client.post(
            "/api/conversations",
            json={
                "project_id": conftest.board_scope_params()["project_public_id"],
                "initial_message": "Scoped home start opener",
            },
            headers=conftest.session_headers(),
        )
        assert response.status_code == 200
        created = response.json()

        identity_store = app_module.app.state.identity_store
        session = identity_store.validate_session(conftest.TEST_SESSION_TOKEN)
        assert session is not None
        user = identity_store.get_user(session["user_id"])
        assert user is not None
        workspace = identity_store.active_organization_for_session(session, user_id=user["id"])
        assert workspace is not None
        chat_session = identity_store.get_chat_session_by_hash(
            organization_id=workspace["id"],
            session_hash=created["conversation_id"],
        )
        assert chat_session is not None

        messages = app_module.store.get_recent(chat_session["id"], count=10)
        assert len(messages) == 1
        assert messages[0]["sender"] == "user"
        assert messages[0]["text"] == "Scoped home start opener"
        assert messages[0]["channel"] == "general"
    finally:
        client.close()
        tmp.cleanup()
