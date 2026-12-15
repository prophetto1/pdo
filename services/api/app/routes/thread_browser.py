"""Signed-in views and controller leases for existing local conversation tabs."""

from contextlib import asynccontextmanager
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.auth.local_runtime import is_local_runtime_request, require_local_runtime_session
from app.runtime.thread_browser import ControlConflict, TabUnavailable, ThreadBrowserRegistry
from app.session_scope import SessionScope, SessionScopeError, bind_project_session_chat_scope, resolve_session_scope


def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"


@asynccontextmanager
async def tab_lifespan(app):
    registry = ThreadBrowserRegistry()
    app.state.thread_browsers = registry
    try:
        yield
    finally:
        registry.close()


router = APIRouter(
    prefix="/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/chats/{chat_hash}/browser-tabs",
    dependencies=[Depends(private_response)],
    lifespan=tab_lifespan,
)


def conversation(chat_hash: str, request: Request, scope: SessionScope = Depends(resolve_session_scope)):
    try:
        return bind_project_session_chat_scope(request.app.state.session_chat_store, scope, chat_hash=chat_hash)
    except SessionScopeError as exc:
        raise HTTPException(404, "Conversation not found") from exc


def scoped_tab(request: Request, tab_id: str, scope: SessionScope = Depends(conversation)):
    registry: ThreadBrowserRegistry | None = getattr(request.app.state, "thread_browsers", None)
    if registry:
        try:
            return registry.lookup(scope, tab_id)
        except TabUnavailable:
            pass
    raise HTTPException(404, "Browser tab not found")


def editor(scope: SessionScope = Depends(conversation), _operator: dict = Depends(require_local_runtime_session)):
    # Write authority comes from the shared project write-role gate in
    # resolve_session_scope; this dependency only adds host-action authority.
    return scope


class ControlRequest(BaseModel, extra="forbid"):
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{24,96}$")
    action: Literal["claim", "renew", "release"]


class PointerRequest(BaseModel, extra="forbid"):
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{24,96}$")
    x: float = Field(ge=0, le=1, allow_inf_nan=False)
    y: float = Field(ge=0, le=1, allow_inf_nan=False)

class BrowserTabResponse(BaseModel):
    id: str
    title: str
    runtime: str
    controller: Literal["runtime", "you", "operator"]


class BrowserListResponse(BaseModel):
    items: list[BrowserTabResponse]
    can_control: bool


class BrowserFrameResponse(BrowserTabResponse):
    png: str


@router.get("", response_model=BrowserListResponse)
def list_tabs(request: Request, scope: SessionScope = Depends(conversation)):
    registry = getattr(request.app.state, "thread_browsers", None)
    tab = registry.lookup(scope) if registry else None
    can_control = bool(tab and scope.project_membership_role != "viewer" and
                       is_local_runtime_request(request))
    try:
        return {"items": [tab.description(scope.user_id)] if tab else [], "can_control": can_control}
    except TabUnavailable:
        return {"items": [], "can_control": False}


@router.get("/{tab_id}/frame", response_model=BrowserFrameResponse)
def tab_frame(tab=Depends(scoped_tab), scope: SessionScope = Depends(conversation)):
    try:
        return tab.frame(scope.user_id)
    except TabUnavailable as exc:
        raise HTTPException(404, "Browser tab not found") from exc
    except (RuntimeError, TimeoutError, OSError) as exc:
        raise HTTPException(503, "The runtime browser is unavailable") from exc


@router.post("/{tab_id}/control", response_model=BrowserTabResponse)
def tab_control(payload: ControlRequest, tab=Depends(scoped_tab), scope: SessionScope = Depends(editor)):
    try:
        return tab.control(scope.user_id, payload.token, payload.action)
    except TabUnavailable as exc:
        raise HTTPException(404, "Browser tab not found") from exc
    except ControlConflict as exc:
        raise HTTPException(409, "Browser control has changed") from exc


@router.post("/{tab_id}/click", status_code=204)
def tab_click(payload: PointerRequest, tab=Depends(scoped_tab), scope: SessionScope = Depends(editor)):
    try:
        tab.operator_click(scope.user_id, payload.token, payload.x, payload.y)
    except TabUnavailable as exc:
        raise HTTPException(404, "Browser tab not found") from exc
    except ControlConflict as exc:
        raise HTTPException(409, "Browser control has changed") from exc
    except (RuntimeError, TimeoutError, OSError) as exc:
        raise HTTPException(503, "The runtime browser is unavailable") from exc
