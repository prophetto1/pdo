"""SEC-003 / TASK-005: bound agent tokens cannot query a foreign board."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from starlette.requests import Request

from app.runtime.registry import RuntimeRegistry
from app.session_scope import SessionScope, SessionScopeError, resolve_agent_message_scope


class _FakeIdentity:
    def get_organization_by_public_id(self, public_id: str):
        if public_id in ("ws-a", "ws-b"):
            return {"id": f"id-{public_id}", "public_id": public_id, "status": "active"}
        return None

    def get_chat_session_by_hash(self, *, organization_id: str, session_hash: str):
        key = (organization_id, session_hash)
        table = {
            ("id-ws-a", "sess-a"): {
                "id": "chat-a",
                "session_hash": "sess-a",
                "status": "active",
            },
            ("id-ws-b", "sess-b"): {
                "id": "chat-b",
                "session_hash": "sess-b",
                "status": "active",
            },
        }
        return table.get(key)


def _request(app: FastAPI, *, query: str, authorization: str) -> Request:
    headers = [(b"authorization", authorization.encode())]
    return Request(
        {
            "type": "http",
            "asgi": {"spec_version": "2.3", "version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/messages",
            "raw_path": b"/api/messages",
            "query_string": query.encode(),
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
            "app": app,
        }
    )


def test_bound_token_rejects_foreign_board(monkeypatch):
    from app import session_scope as ss

    reg = RuntimeRegistry(data_dir=".")
    reg.seed({"grok": {"label": "Grok", "color": "#1"}})
    reg_result = reg.register("grok")
    token = reg_result["token"]
    name = reg_result["name"]
    assert reg.bind_board_scope(
        name,
        organization_id="id-ws-a",
        project_id="project-a",
        chat_session_id="chat-a",
    )

    app = FastAPI()
    app.state.identity_store = _FakeIdentity()

    def _fake_build(_identity, *, organization_public_id, project_public_id, session_hash):
        if organization_public_id == "ws-a" and session_hash == "sess-a":
            return SessionScope(
                organization_id="id-ws-a",
                organization_public_id="ws-a",
                project_id="project-a",
                project_public_id=project_public_id,
                project_membership_role="owner",
                chat_session_id="chat-a",
                session_hash="sess-a",
                membership_role="owner",
                user_id="u1",
            )
        if organization_public_id == "ws-b" and session_hash == "sess-b":
            return SessionScope(
                organization_id="id-ws-b",
                organization_public_id="ws-b",
                project_id="project-b",
                project_public_id=project_public_id,
                project_membership_role="owner",
                chat_session_id="chat-b",
                session_hash="sess-b",
                membership_role="owner",
                user_id="u1",
            )
        raise SessionScopeError("not found")

    monkeypatch.setattr(ss, "build_runtime_chat_scope", _fake_build)

    ok_req = _request(
        app,
        query="organization_public_id=ws-a&project_public_id=project-a&session_hash=sess-a",
        authorization=f"Bearer {token}",
    )
    scope, sender = resolve_agent_message_scope(ok_req, registry=reg)
    assert sender == name
    assert scope.chat_session_id == "chat-a"

    foreign = _request(
        app,
        query="organization_public_id=ws-b&project_public_id=project-b&session_hash=sess-b",
        authorization=f"Bearer {token}",
    )
    try:
        resolve_agent_message_scope(foreign, registry=reg)
        raise AssertionError("expected HTTPException")
    except HTTPException as exc:
        assert exc.status_code == 403
        assert "not bound" in str(exc.detail).lower()


def test_unbound_token_cannot_select_requested_board(monkeypatch):
    from app import session_scope as ss

    reg = RuntimeRegistry(data_dir=".")
    reg.seed({"grok": {"label": "Grok", "color": "#1"}})
    reg_result = reg.register("grok")
    token = reg_result["token"]

    app = FastAPI()
    app.state.identity_store = _FakeIdentity()

    def _fake_build(_identity, *, organization_public_id, project_public_id, session_hash):
        return SessionScope(
            organization_id="id-ws-b",
            organization_public_id=organization_public_id,
            project_id="project-b",
            project_public_id=project_public_id,
            project_membership_role="owner",
            chat_session_id="chat-b",
            session_hash=session_hash,
            membership_role="owner",
            user_id="u1",
        )

    monkeypatch.setattr(ss, "build_runtime_chat_scope", _fake_build)
    req = _request(
        app,
        query="organization_public_id=ws-b&project_public_id=project-b&session_hash=sess-b",
        authorization=f"Bearer {token}",
    )
    try:
        resolve_agent_message_scope(req, registry=reg)
        raise AssertionError("expected HTTPException")
    except HTTPException as exc:
        assert exc.status_code == 403
        assert exc.detail == "token not bound to a project board"
