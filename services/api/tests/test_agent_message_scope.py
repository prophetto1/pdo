"""Agent message scope resolver tests (ADR-001 Phase 1 Task 4)."""

from __future__ import annotations

import importlib
import tempfile

import pytest
from fastapi import HTTPException
from starlette.requests import Request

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
            "agents": {
                "codex": {
                    "command": "codex",
                    "cwd": "..",
                    "color": "#10a37f",
                    "label": "Codex",
                }
            },
            "routing": {"default": "none", "max_agent_hops": 4},
            "images": {"upload_dir": f"{tmp.name}/uploads", "max_size_mb": 10},
            "mcp": {"http_port": 8841, "sse_port": 8842},
        },
        session_token="agent-scope-test",
    )
    identity = SqlAlchemyIdentityStore(postgres_db)
    app_module.app.state.identity_store = identity
    conftest.mint_test_session(app_module)
    return app_module, tmp


def _request(
    app,
    *,
    query: str = "",
    authorization: str = "",
) -> Request:
    headers = []
    if authorization:
        headers.append((b"authorization", authorization.encode()))
    scope = {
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
    return Request(scope)


def test_build_runtime_chat_scope_resolves_active_session(postgres_db):
    from app.session_scope import build_runtime_chat_scope

    app_module, tmp = _configured_app(postgres_db)
    try:
        scope_params = conftest.board_scope_params()
        resolved = build_runtime_chat_scope(
            app_module.app.state.identity_store,
            organization_public_id=scope_params["organization_public_id"],
            project_public_id=scope_params["project_public_id"],
            session_hash=scope_params["session_hash"],
        )
        assert resolved.session_hash == scope_params["session_hash"]
        assert resolved.chat_session_id
        assert resolved.membership_role == "owner"
    finally:
        tmp.cleanup()


def test_resolve_agent_message_scope_requires_scope_params(postgres_db):
    from app.session_scope import resolve_agent_message_scope

    app_module, tmp = _configured_app(postgres_db)
    try:
        registration = app_module.registry.register("codex")
        token = registration["token"]
        request = _request(app_module.app, authorization=f"Bearer {token}")

        with pytest.raises(HTTPException) as exc:
            resolve_agent_message_scope(request, registry=app_module.registry)

        assert exc.value.status_code == 400
    finally:
        tmp.cleanup()


def test_resolve_agent_message_scope_rejects_invalid_token(postgres_db):
    from app.session_scope import resolve_agent_message_scope

    app_module, tmp = _configured_app(postgres_db)
    try:
        scope = conftest.board_scope_params()
        query = (
            f"organization_public_id={scope['organization_public_id']}"
            f"&project_public_id={scope['project_public_id']}"
            f"&session_hash={scope['session_hash']}"
        )
        request = _request(app_module.app, query=query, authorization="Bearer bad-token")

        with pytest.raises(HTTPException) as exc:
            resolve_agent_message_scope(request, registry=app_module.registry)

        assert exc.value.status_code == 403
    finally:
        tmp.cleanup()


def test_resolve_agent_message_scope_rejects_unbound_agent_bearer(postgres_db):
    from app.session_scope import resolve_agent_message_scope

    app_module, tmp = _configured_app(postgres_db)
    try:
        registration = app_module.registry.register("codex")
        token = registration["token"]
        scope = conftest.board_scope_params()
        query = (
            f"organization_public_id={scope['organization_public_id']}"
            f"&project_public_id={scope['project_public_id']}"
            f"&session_hash={scope['session_hash']}"
        )
        request = _request(
            app_module.app,
            query=query,
            authorization=f"Bearer {token}",
        )

        with pytest.raises(HTTPException) as exc:
            resolve_agent_message_scope(request, registry=app_module.registry)

        assert exc.value.status_code == 403
        assert exc.value.detail == "token not bound to a project board"
    finally:
        tmp.cleanup()


def test_resolve_agent_message_scope_accepts_exact_project_board_binding(postgres_db):
    from app.session_scope import build_runtime_chat_scope, resolve_agent_message_scope

    app_module, tmp = _configured_app(postgres_db)
    try:
        registration = app_module.registry.register("codex")
        token = registration["token"]
        scope = conftest.board_scope_params()
        resolved = build_runtime_chat_scope(
            app_module.app.state.identity_store,
            organization_public_id=scope["organization_public_id"],
            project_public_id=scope["project_public_id"],
            session_hash=scope["session_hash"],
        )
        assert app_module.registry.bind_board_scope(
            registration["name"],
            organization_id=resolved.organization_id,
            project_id=resolved.project_id,
            chat_session_id=resolved.chat_session_id,
        )
        query = (
            f"organization_public_id={scope['organization_public_id']}"
            f"&project_public_id={scope['project_public_id']}"
            f"&session_hash={scope['session_hash']}"
        )
        request = _request(
            app_module.app,
            query=query,
            authorization=f"Bearer {token}",
        )

        resolved_scope, sender = resolve_agent_message_scope(
            request,
            registry=app_module.registry,
        )

        assert sender == registration["name"]
        assert resolved_scope.session_hash == scope["session_hash"]
        assert resolved_scope.project_public_id == scope["project_public_id"]
    finally:
        tmp.cleanup()


def test_routing_chat_session_id_does_not_fall_back_to_legacy():
    from app.session_scope import routing_chat_session_id

    assert routing_chat_session_id() is None
