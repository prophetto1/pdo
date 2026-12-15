"""Project-scoped parent-session and child-chat API contracts."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.pdo_chat_bundles import PdoChatBundleWriter
from app.pdo_repository import PdoRepositoryError
from app.routes.thread_browser import router as thread_browser_router
from app.session_scope import SessionScope, resolve_session_scope
from app.stores.session_chats_db import SessionChatError
from app.runtime.chat_scope import RuntimeChatScopeError


router = APIRouter(tags=["session-chats"])
router.include_router(thread_browser_router)

ChatHash = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=80),
]


class SessionChatResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_hash: str
    chat_hash: str
    title: str
    position: int
    is_main: bool
    is_open: bool
    has_unread: bool = False
    status: str
    archived_at: str | None = None


class SessionChatListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_hash: str
    items: list[SessionChatResponse]
    open_chat_hashes: list[str]


class SessionChatCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="New Chat", min_length=1, max_length=240)


class SessionChatUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=240)
    is_open: bool | None = None

    @model_validator(mode="after")
    def require_change(self):
        if self.title is None and self.is_open is None:
            raise ValueError("title or is_open is required")
        return self


class SessionChatOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chat_hashes: list[ChatHash] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def require_unique_chat_hashes(self):
        normalized = [chat_hash.strip() for chat_hash in self.chat_hashes]
        if any(not chat_hash for chat_hash in normalized):
            raise ValueError("chat_hashes cannot contain blank values")
        if len(set(normalized)) != len(normalized):
            raise ValueError("chat_hashes must be unique")
        self.chat_hashes = normalized
        return self


def _store(request: Request):
    store = getattr(request.app.state, "session_chat_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="session chat store is unavailable")
    return store


def _project_bundle_writer(
    request: Request,
    scope: SessionScope,
) -> PdoChatBundleWriter | None:
    repositories = getattr(request.app.state, "repository_catalog_store", None)
    if repositories is None:
        return None
    roots = repositories.list_project_repository_paths(scope.organization_id)
    repository_root = roots.get(str(scope.project_id))
    if not repository_root:
        return None
    return PdoChatBundleWriter(repository_root)


def _raise_domain_error(exc: SessionChatError | RuntimeChatScopeError) -> None:
    if exc.code == "session_not_found":
        status = 404
    elif exc.code in {
        "chat.runtime_active",
        "runtime.chat_mapping_invalid",
        "invalid_chat_order",
        "chat_catalog_limit",
        "last_open_chat_required",
        "open_chat_limit",
    }:
        status = 409
    else:
        status = 422
    raise HTTPException(
        status_code=status,
        detail={"code": exc.code, "message": str(exc)},
    ) from exc


@router.get(
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/chats",
    response_model=SessionChatListResponse,
)
def list_session_chats(
    request: Request,
    scope: SessionScope = Depends(resolve_session_scope),
) -> SessionChatListResponse:
    result = _store(request).list_chats(
        organization_id=scope.organization_id,
        project_id=scope.project_id,
        session_hash=scope.session_hash,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="not found")
    return SessionChatListResponse.model_validate(result)


@router.post(
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/chats",
    response_model=SessionChatResponse,
    status_code=201,
)
def create_session_chat(
    payload: SessionChatCreateRequest,
    request: Request,
    scope: SessionScope = Depends(resolve_session_scope),
) -> SessionChatResponse:
    writer = _project_bundle_writer(request, scope)

    def before_commit(catalog: dict) -> None:
        if writer is None:
            return
        writer.reconcile(
            organization_public_id=scope.organization_public_id,
            project_public_id=scope.project_public_id,
            catalog=catalog,
        )

    try:
        result = _store(request).create_chat(
            organization_id=scope.organization_id,
            project_id=scope.project_id,
            session_hash=scope.session_hash,
            created_by_user_id=scope.user_id,
            title=payload.title,
            before_commit=before_commit,
        )
    except SessionChatError as exc:
        _raise_domain_error(exc)
    except PdoRepositoryError as exc:
        raise HTTPException(
            status_code=409 if exc.code.endswith(("invalid", "mismatch")) else 503,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    return SessionChatResponse.model_validate(result)


@router.put(
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/chats/order",
    response_model=SessionChatListResponse,
)
def reorder_session_chats(
    payload: SessionChatOrderRequest,
    request: Request,
    scope: SessionScope = Depends(resolve_session_scope),
) -> SessionChatListResponse:
    writer = _project_bundle_writer(request, scope)

    def before_commit(catalog: dict) -> None:
        if writer is None:
            return
        writer.reconcile(
            organization_public_id=scope.organization_public_id,
            project_public_id=scope.project_public_id,
            catalog=catalog,
        )

    try:
        result = _store(request).reorder_open_chats(
            organization_id=scope.organization_id,
            project_id=scope.project_id,
            session_hash=scope.session_hash,
            chat_hashes=payload.chat_hashes,
            before_commit=before_commit,
        )
    except SessionChatError as exc:
        _raise_domain_error(exc)
    except PdoRepositoryError as exc:
        raise HTTPException(
            status_code=409 if exc.code.endswith(("invalid", "mismatch")) else 503,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="not found")
    return SessionChatListResponse.model_validate(result)


@router.patch(
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/chats/{chat_hash}",
    response_model=SessionChatResponse,
)
def update_session_chat(
    chat_hash: ChatHash,
    payload: SessionChatUpdateRequest,
    request: Request,
    scope: SessionScope = Depends(resolve_session_scope),
) -> SessionChatResponse:
    writer = _project_bundle_writer(request, scope)

    def before_commit(catalog: dict) -> None:
        if writer is None:
            return
        writer.reconcile(
            organization_public_id=scope.organization_public_id,
            project_public_id=scope.project_public_id,
            catalog=catalog,
        )

    try:
        result = _store(request).update_chat(
            organization_id=scope.organization_id,
            project_id=scope.project_id,
            session_hash=scope.session_hash,
            chat_hash=chat_hash,
            title=payload.title,
            is_open=payload.is_open,
            before_commit=before_commit,
        )
    except (SessionChatError, RuntimeChatScopeError) as exc:
        _raise_domain_error(exc)
    except PdoRepositoryError as exc:
        raise HTTPException(
            status_code=409 if exc.code.endswith(("invalid", "mismatch")) else 503,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="not found")
    return SessionChatResponse.model_validate(result)
