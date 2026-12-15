"""The workspace-session scope seam.

``SessionScope`` + ``resolve_session_scope`` are the single enforcement
seam every workspace-session-scoped route, WebSocket, and MCP surface
depends on. Resolution never falls back to global runtime state.

1. resolve   — workspace public id + session hash -> internal scope, or 404
2. authorize — the session user's active workspace membership, or 404
               (never 403: a non-member must not distinguish existence)
3. bind      — the chat session must belong to the authorized workspace
"""

from __future__ import annotations

import contextvars
from typing import Any, Literal

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth.deps import current_session
from app.auth.session_transport import session_token_from_request
from app.auth.tenancy import require_project_write_role

_active_chat_session_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "active_chat_session_id",
    default=None,
)

DEFAULT_SESSION_CHANNEL = "general"
LEGACY_GLOBAL_SESSION_HASH = "legacy_global_runtime"
LEGACY_GLOBAL_CHAT_SESSION_ID = "ffffffff-ffff-4fff-bfff-fffffffffff1"
LEGACY_WORKSPACE_PREFIX = "wsp_"
LEGACY_SESSION_PREFIX = "sess_"


class SessionScopeError(Exception):
    """Scope could not be resolved. Map to HTTP 404 at route boundaries."""


class SessionScope(BaseModel):
    user_id: str
    organization_id: str
    organization_public_id: str
    membership_role: Literal["owner", "admin", "member"]
    project_id: str
    project_public_id: str
    project_membership_role: Literal["owner", "editor", "viewer"]
    chat_session_id: str
    session_hash: str
    chat_hash: str | None = None
    channel: str = Field(default=DEFAULT_SESSION_CHANNEL)


def canonical_organization_public_id(value: str) -> str:
    normalized = str(value or "").strip()
    if normalized.startswith(LEGACY_WORKSPACE_PREFIX):
        return normalized[len(LEGACY_WORKSPACE_PREFIX) :]
    return normalized


def canonical_session_hash(value: str) -> str:
    normalized = str(value or "").strip()
    if normalized.startswith(LEGACY_SESSION_PREFIX):
        return normalized[len(LEGACY_SESSION_PREFIX) :]
    return normalized


def build_session_scope(
    store,
    *,
    user_id: str,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
    channel: str | None = None,
) -> SessionScope:
    organization = store.get_organization_by_public_id(
        canonical_organization_public_id(organization_public_id)
    )
    if organization is None or organization.get("status") != "active":
        raise SessionScopeError("organization not found")

    membership = store.get_membership(organization_id=organization["id"], user_id=user_id)
    if membership is None or membership.get("status") != "active":
        raise SessionScopeError("organization membership not found")

    project = store.get_project_by_public_id(
        organization_id=organization["id"],
        project_public_id=str(project_public_id or "").strip(),
    )
    if project is None or project.get("status") != "active":
        raise SessionScopeError("project not found")

    project_membership = store.get_project_membership(
        organization_id=organization["id"],
        project_id=project["id"],
        user_id=user_id,
    )
    if project_membership is None or project_membership.get("status") != "active":
        raise SessionScopeError("project membership not found")

    normalized_hash = canonical_session_hash(session_hash)
    if not normalized_hash:
        raise SessionScopeError("session hash is required")

    chat_session = store.get_chat_session_by_hash(
        organization_id=organization["id"],
        session_hash=normalized_hash,
    )
    if (
        chat_session is None
        or chat_session.get("status") != "active"
        or chat_session.get("archived_at") is not None
    ):
        raise SessionScopeError("chat session not found")
    if str(chat_session.get("project_id") or "") != str(project["id"]):
        raise SessionScopeError("chat session not found")

    resolved_channel = str(channel or DEFAULT_SESSION_CHANNEL).strip() or DEFAULT_SESSION_CHANNEL
    return SessionScope(
        user_id=user_id,
        organization_id=organization["id"],
        organization_public_id=organization["public_id"],
        membership_role=membership["role"],
        project_id=project["id"],
        project_public_id=project["project_public_id"],
        project_membership_role=project_membership["role"],
        chat_session_id=chat_session["id"],
        session_hash=chat_session["session_hash"],
        channel=resolved_channel,
    )


def resolve_session_scope(
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
    request: Request,
    session: dict[str, Any] = Depends(current_session),
) -> SessionScope:
    store = request.app.state.identity_store
    try:
        scope = build_session_scope(
            store,
            user_id=session["user_id"],
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            session_hash=session_hash,
        )
    except SessionScopeError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    require_project_write_role(request, scope.project_membership_role)
    return scope


def bind_project_session_chat_scope(
    session_chat_store,
    parent_scope: SessionScope,
    *,
    chat_hash: str,
) -> SessionScope:
    normalized_chat_hash = str(chat_hash or "").strip()
    if not normalized_chat_hash:
        raise SessionScopeError("chat hash is required")
    child = session_chat_store.resolve_chat(
        organization_id=parent_scope.organization_id,
        project_id=parent_scope.project_id,
        session_hash=parent_scope.session_hash,
        chat_hash=normalized_chat_hash,
        require_open=True,
    )
    if child is None:
        raise SessionScopeError("chat not found")
    return parent_scope.model_copy(
        update={
            "chat_session_id": child["chat_session_id"],
            "chat_hash": child["chat_hash"],
        }
    )


def session_scoped(stmt, model, chat_session_id: str | SessionScope):
    """Append the authorized chat-session filter for scoped board stores."""
    import uuid

    scope_id = (
        chat_session_id.chat_session_id
        if isinstance(chat_session_id, SessionScope)
        else chat_session_id
    )
    return stmt.where(model.chat_session_id == uuid.UUID(str(scope_id)))


def active_chat_session_id() -> str | None:
    return _active_chat_session_id.get()


def bind_active_chat_session_id(chat_session_id: str):
    return _active_chat_session_id.set(chat_session_id)


def reset_active_chat_session_id(token) -> None:
    _active_chat_session_id.reset(token)


def routing_chat_session_id() -> str | None:
    return active_chat_session_id()


def build_runtime_chat_scope(
    identity_store,
    *,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
    channel: str | None = None,
) -> SessionScope:
    """Active organization + project + chat session without user-session auth."""
    organization = identity_store.get_organization_by_public_id(
        canonical_organization_public_id(organization_public_id)
    )
    if organization is None or organization.get("status") != "active":
        raise SessionScopeError("organization not found")

    project = identity_store.get_project_by_public_id(
        organization_id=organization["id"],
        project_public_id=str(project_public_id or "").strip(),
    )
    if project is None or project.get("status") != "active":
        raise SessionScopeError("project not found")

    normalized_hash = canonical_session_hash(session_hash)
    if not normalized_hash:
        raise SessionScopeError("session hash is required")

    chat_session = identity_store.get_chat_session_by_hash(
        organization_id=organization["id"],
        session_hash=normalized_hash,
    )
    if chat_session is None or chat_session.get("status") != "active":
        raise SessionScopeError("chat session not found")
    if str(chat_session.get("project_id") or "") != str(project["id"]):
        raise SessionScopeError("chat session not found")

    resolved_channel = str(channel or DEFAULT_SESSION_CHANNEL).strip() or DEFAULT_SESSION_CHANNEL
    return SessionScope(
        user_id=chat_session["created_by_user_id"],
        organization_id=organization["id"],
        organization_public_id=organization["public_id"],
        membership_role="owner",
        project_id=project["id"],
        project_public_id=project["project_public_id"],
        project_membership_role="owner",
        chat_session_id=chat_session["id"],
        session_hash=chat_session["session_hash"],
        channel=resolved_channel,
    )


def build_bound_runtime_chat_scope(
    identity_store,
    *,
    organization_id: str,
    project_id: str,
    chat_session_id: str,
    channel: str | None = None,
) -> SessionScope:
    """Resolve the immutable internal scope carried by a governed runtime bearer."""
    organization = identity_store.get_organization_by_id(organization_id)
    if organization is None or organization.get("status") != "active":
        raise SessionScopeError("organization not found")
    project = identity_store.get_project(
        organization_id=organization["id"],
        project_id=project_id,
    )
    if project is None or project.get("status") != "active":
        raise SessionScopeError("project not found")
    chat_session = identity_store.get_chat_session_by_id(
        organization_id=organization["id"],
        project_id=project["id"],
        chat_session_id=chat_session_id,
    )
    if chat_session is None or chat_session.get("status") != "active":
        raise SessionScopeError("chat session not found")
    resolved_channel = str(channel or DEFAULT_SESSION_CHANNEL).strip() or DEFAULT_SESSION_CHANNEL
    return SessionScope(
        user_id=chat_session["created_by_user_id"],
        organization_id=organization["id"],
        organization_public_id=organization["public_id"],
        membership_role="owner",
        project_id=project["id"],
        project_public_id=project["project_public_id"],
        project_membership_role="owner",
        chat_session_id=chat_session["id"],
        session_hash=chat_session["session_hash"],
        channel=resolved_channel,
    )


def resolve_agent_message_scope(
    request: Request,
    *,
    registry,
) -> tuple[SessionScope, str]:
    """Agent bearer + scope query params for GET /api/messages and POST /api/send."""
    identity = getattr(request.app.state, "identity_store", None)
    if identity is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")

    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing Authorization: Bearer <token>")
    token = auth[7:].strip()
    inst = registry.resolve_token(token) if registry else None
    if not inst:
        raise HTTPException(status_code=403, detail="invalid or expired token")

    organization_public_id = request.query_params.get("organization_public_id", "").strip()
    project_public_id = request.query_params.get("project_public_id", "").strip()
    session_hash = request.query_params.get("session_hash", "").strip()
    if not organization_public_id or not project_public_id or not session_hash:
        raise HTTPException(
            status_code=400,
            detail=(
                "organization_public_id, project_public_id, and session_hash "
                "query params are required"
            ),
        )

    try:
        scope = build_runtime_chat_scope(
            identity,
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            session_hash=session_hash,
        )
    except SessionScopeError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc

    # Board APIs require an exact three-part token binding. A legacy unbound
    # agent token may exist for non-board work, but it cannot select a board.
    bound_organization = str(inst.get("organization_id") or "").strip()
    bound_project = str(inst.get("project_id") or "").strip()
    bound_sid = str(inst.get("chat_session_id") or "").strip()
    if not bound_organization or not bound_project or not bound_sid:
        raise HTTPException(status_code=403, detail="token not bound to a project board")
    if (
        bound_organization != str(scope.organization_id)
        or bound_project != str(scope.project_id)
        or bound_sid != str(scope.chat_session_id)
    ):
        raise HTTPException(status_code=403, detail="token not bound to this board")

    return scope, inst["name"]


def resolve_board_scope(request: Request) -> SessionScope:
    """Resolve workspace+session scope from query params and the session token."""
    identity = getattr(request.app.state, "identity_store", None)
    if identity is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")

    token = session_token_from_request(request)
    if not token:
        raise HTTPException(status_code=401, detail="missing session token")
    session = identity.validate_session(token)
    if session is None:
        raise HTTPException(status_code=401, detail="invalid or expired session")

    organization_public_id = request.query_params.get("organization_public_id", "").strip()
    project_public_id = request.query_params.get("project_public_id", "").strip()
    session_hash = request.query_params.get("session_hash", "").strip()
    if not organization_public_id or not project_public_id or not session_hash:
        raise HTTPException(
            status_code=400,
            detail=(
                "organization_public_id, project_public_id, and session_hash "
                "query params are required"
            ),
        )
    try:
        scope = build_session_scope(
            identity,
            user_id=session["user_id"],
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            session_hash=session_hash,
        )
    except SessionScopeError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    require_project_write_role(request, scope.project_membership_role)
    return scope


def resolve_board_scope_from_token(
    identity_store,
    *,
    user_id: str,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
) -> SessionScope:
    try:
        return build_session_scope(
            identity_store,
            user_id=user_id,
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            session_hash=session_hash,
        )
    except SessionScopeError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc


def resolve_board_scope_for_user(
    request: Request,
    *,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
) -> SessionScope:
    """Resolve board scope from body/query ids + cookie session (POST-friendly).

    Fail-closed: missing/invalid session → 401; unknown or non-member board → 404.
    Used by room Call and other body-scoped board mutations that cannot use
    path params with Depends(resolve_session_scope).
    """
    identity = getattr(request.app.state, "identity_store", None)
    if identity is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")

    token = session_token_from_request(request)
    if not token:
        raise HTTPException(status_code=401, detail="missing session token")
    session = identity.validate_session(token)
    if session is None:
        raise HTTPException(status_code=401, detail="invalid or expired session")

    try:
        scope = build_session_scope(
            identity,
            user_id=session["user_id"],
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            session_hash=session_hash,
        )
    except SessionScopeError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    require_project_write_role(request, scope.project_membership_role)
    return scope
