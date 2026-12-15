"""Human terminal list/get/input belong to the signed-in local runtime.

Wrapper POST /api/terminal/{name} remains agent-token auth (not tested here).
There is no platform-operator role to grant.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth.session_transport import SESSION_COOKIE_NAME
from app.routes.terminal import TerminalApiState, create_terminal_router


class _FakeIdentity:
    def __init__(self):
        self.sessions: dict[str, dict] = {}

    def validate_session(self, token: str):
        return self.sessions.get(token)

    def get_user(self, user_id: str):
        return {"id": user_id, "email": f"{user_id}@example.com"}


def _build_app():
    identity = _FakeIdentity()
    identity.sessions["tok-owner"] = {"user_id": "owner-user"}
    identity.sessions["tok-member"] = {"user_id": "normal-user"}

    snapshots: dict = {}
    lock = threading.Lock()
    registry = SimpleNamespace(
        get_all_names=lambda: ["codex"],
        resolve_name=lambda name: name,
    )

    state = TerminalApiState(
        snapshots=snapshots,
        snapshots_lock=lock,
        get_registry=lambda: registry,
        resolve_authenticated_agent=lambda _req: None,
        extract_agent_token=lambda _req: "",
        get_event_stream=lambda: None,
        get_data_dir=lambda: ".",
    )

    app = FastAPI()
    app.state.identity_store = identity
    app.include_router(create_terminal_router(state))
    return app


def test_human_terminal_get_allows_signed_in_local_runtime():
    app = _build_app()
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, "tok-owner")
    allowed = client.get("/api/terminal/codex")
    assert allowed.status_code == 200
    assert allowed.json()["ok"] is True


def test_human_terminal_list_and_input_allow_signed_in_local_runtime():
    app = _build_app()
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, "tok-member")
    assert client.get("/api/terminal-runtimes").status_code == 200
    response = client.post("/api/terminal/codex/input", json={"keys": "y\n"})
    assert response.status_code in (200, 404)
    assert response.status_code != 403


def test_human_terminal_missing_session_401():
    app = _build_app()
    client = TestClient(app)
    assert client.get("/api/terminal/codex").status_code == 401
    assert client.get("/api/terminal-runtimes").status_code == 401
