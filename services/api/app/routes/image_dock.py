"""Scoped REST and WebSocket contracts for the PDO Image dock."""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from app.auth.local_runtime import is_local_runtime_request, require_local_runtime_session
from app.auth.session_transport import session_token_from_websocket
from app.auth.tenancy import ProjectContext, resolve_project_context
from app.host_folder_picker import FolderPickCancelled, FolderPickUnavailable, pick_host_folder
from app.image_dock import IMAGE_FEATURE, ImageDockError
from app.image_watch import ImageWatcherUnavailable
from app.security import WEBSOCKET_ORIGIN_CLOSE_CODE, websocket_origin_rejection_reason
from app.session_scope import SessionScope, SessionScopeError, build_session_scope, resolve_session_scope


router = APIRouter(tags=["image-dock"])
_picker_lock = asyncio.Lock()


class ImageLocationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feature: str
    source: str
    location_kind: str
    availability: str
    display_name: str
    display_path: str | None = None
    resettable: bool
    location_id: str | None = None
    location_revision: str
    host_revision: str


class ImageFolderPickResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cancelled: bool
    location: ImageLocationResponse


class ImageItemResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    image_id: str
    name: str
    media_type: str
    byte_size: int
    modified_at: float
    readable: bool


class ImageInventoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location: ImageLocationResponse
    items: list[ImageItemResponse] = Field(default_factory=list)


def _service(request_or_websocket):
    service = getattr(request_or_websocket.app.state, "image_dock_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail={
            "code": "image_dock_unavailable",
            "message": "The Image dock service is unavailable.",
        })
    return service


def _watch_service(request_or_websocket):
    return getattr(request_or_websocket.app.state, "image_watch_service", None)


def _require_local_runtime(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(
            status_code=403,
            detail="Image folder control requires the loopback runtime",
        )


def _include_full_path(request: Request, ctx: ProjectContext) -> bool:
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        return False
    return is_local_runtime_request(request)


def _location_response(request: Request, ctx: ProjectContext, location) -> ImageLocationResponse:
    return ImageLocationResponse.model_validate(
        location.public(include_path=_include_full_path(request, ctx))
    )


def _session_location_response(location) -> ImageLocationResponse:
    return ImageLocationResponse.model_validate(location.public(include_path=False))


def _raise_domain_error(exc: ImageDockError) -> None:
    raise HTTPException(
        status_code=exc.status,
        detail={"code": exc.code, "message": str(exc)},
    ) from exc


@router.get(
    "/api/o/{organization_public_id}/projects/{project_public_id}/dock-locations/image",
    response_model=ImageLocationResponse,
)
def get_image_location(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> ImageLocationResponse:
    try:
        location = _service(request).get_project_location(ctx)
    except ImageDockError as exc:
        _raise_domain_error(exc)
    return _location_response(request, ctx, location)


@router.post(
    "/api/o/{organization_public_id}/projects/{project_public_id}/dock-locations/image/pick",
    response_model=ImageFolderPickResponse,
)
async def pick_image_location(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    ctx: ProjectContext = Depends(resolve_project_context),
) -> ImageFolderPickResponse:
    _require_local_runtime(request)
    service = _service(request)
    try:
        current = service.get_project_location(ctx)
    except ImageDockError as exc:
        _raise_domain_error(exc)
    async with _picker_lock:
        try:
            selected_path = await run_in_threadpool(
                pick_host_folder,
                title="Select Image dock folder",
                initial_directory=current.root,
            )
        except FolderPickCancelled:
            try:
                current = service.get_project_location(ctx)
            except ImageDockError as exc:
                _raise_domain_error(exc)
            return ImageFolderPickResponse(
                cancelled=True,
                location=_location_response(request, ctx, current),
            )
        except FolderPickUnavailable as exc:
            raise HTTPException(status_code=503, detail={
                "code": "folder_picker_unavailable",
                "message": str(exc),
            }) from exc

    try:
        location = service.select_project_folder(ctx, selected_path)
    except ImageDockError as exc:
        _raise_domain_error(exc)
    watch = _watch_service(request)
    if watch is not None:
        await watch.notify_location_changed(location.scope_key)
    return ImageFolderPickResponse(
        cancelled=False,
        location=_location_response(request, ctx, location),
    )


@router.delete(
    "/api/o/{organization_public_id}/projects/{project_public_id}/dock-locations/image",
    response_model=ImageLocationResponse,
)
async def reset_image_location(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
    ctx: ProjectContext = Depends(resolve_project_context),
) -> ImageLocationResponse:
    _require_local_runtime(request)
    service = _service(request)
    try:
        location = service.reset_project_location(ctx)
    except ImageDockError as exc:
        _raise_domain_error(exc)
    watch = _watch_service(request)
    if watch is not None:
        await watch.notify_location_changed(location.scope_key)
    return _location_response(request, ctx, location)


@router.get(
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/image/items",
    response_model=ImageInventoryResponse,
)
def list_image_items(
    request: Request,
    scope: SessionScope = Depends(resolve_session_scope),
) -> ImageInventoryResponse:
    try:
        location, items = _service(request).list_session_images(scope)
    except ImageDockError as exc:
        _raise_domain_error(exc)
    return ImageInventoryResponse(
        location=_session_location_response(location),
        items=[ImageItemResponse.model_validate(item.public()) for item in items],
    )


@router.get(
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/image/items/{image_id}/content",
)
def get_image_content(
    image_id: str,
    request: Request,
    location_revision: str = Query(min_length=64, max_length=64),
    scope: SessionScope = Depends(resolve_session_scope),
) -> Response:
    try:
        content = _service(request).open_session_image(
            scope,
            image_id,
            expected_location_revision=location_revision,
        )
    except ImageDockError as exc:
        _raise_domain_error(exc)
    headers = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if content.media_type == "image/svg+xml":
        headers["Content-Security-Policy"] = (
            "sandbox; default-src 'none'; style-src 'unsafe-inline'"
        )
    headers["Content-Disposition"] = (
        "inline; filename*=UTF-8''" + quote(content.name, safe="")
    )
    headers["Content-Length"] = str(content.byte_size)
    return StreamingResponse(
        content.chunks(),
        media_type=content.media_type,
        headers=headers,
        background=BackgroundTask(content.close),
    )


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    await websocket.accept()
    await websocket.close(code=code, reason=reason)


@router.websocket(
    "/ws/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/image"
)
async def image_socket(
    websocket: WebSocket,
    organization_public_id: str,
    project_public_id: str,
    session_hash: str,
) -> None:
    config = getattr(websocket.app.state, "pdo_config", None) or {}
    client_host = websocket.client.host if websocket.client else ""
    origin_error = websocket_origin_rejection_reason(
        websocket.headers.get("origin"),
        config,
        client_host=client_host,
    )
    if origin_error:
        await _close(websocket, WEBSOCKET_ORIGIN_CLOSE_CODE, origin_error)
        return

    identity_store = getattr(websocket.app.state, "identity_store", None)
    token = session_token_from_websocket(websocket)
    auth_session = identity_store.validate_session(token) if identity_store and token else None
    if auth_session is None:
        await _close(websocket, 4003, "unauthorized: a valid auth session is required")
        return
    try:
        scope = build_session_scope(
            identity_store,
            user_id=auth_session["user_id"],
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            session_hash=session_hash,
        )
    except (KeyError, SessionScopeError):
        await _close(websocket, 4004, "not found")
        return

    service = _service(websocket)
    watch = _watch_service(websocket)
    scope_key = (
        f"{scope.organization_id}:{scope.project_id}:{service.host_key}:{IMAGE_FEATURE}"
    )
    expected_generation = (
        await watch.current_generation(scope_key) if watch is not None else 0
    )
    try:
        location = service.get_session_location(scope)
    except (HTTPException, ImageDockError):
        await _close(websocket, 4004, "image location unavailable")
        return

    emit_lock = asyncio.Lock()
    watch_terminal = False

    async def emit_watch_frame(frame: dict[str, Any]) -> None:
        nonlocal watch_terminal
        frame_type = frame.get("type")
        frame_data = frame.get("data") if isinstance(frame.get("data"), dict) else {}
        native_failure = (
            frame_type == "image_watch_unavailable"
            and frame_data.get("reason") == "native_watcher_failed"
        )
        terminal_frame = frame_type == "image_location_changed" or native_failure
        async with emit_lock:
            if watch_terminal:
                return
            if terminal_frame:
                watch_terminal = True
            try:
                await websocket.send_json(frame)
            except RuntimeError:
                watch_terminal = True
                return
            if terminal_frame:
                try:
                    await websocket.close(
                        code=4000 if frame_type == "image_location_changed" else 1011,
                        reason=(
                            "image location changed"
                            if frame_type == "image_location_changed"
                            else "image watcher unavailable"
                        ),
                    )
                except RuntimeError:
                    pass

    await websocket.accept()
    if location.availability != "available" or location.root is None:
        if watch is None:
            await emit_watch_frame({
                "type": "image_watch_unavailable",
                "data": {"reason": "native_watcher_failed"},
            })
            return
        try:
            scope_subscription = await watch.subscribe_scope(
                scope_key=location.scope_key,
                expected_generation=expected_generation,
                emit=emit_watch_frame,
            )
        except ValueError:
            await websocket.close(code=4000, reason="image location changed")
            return
        await emit_watch_frame({
            "type": "image_watch_unavailable",
            "data": {"reason": "folder_unavailable"},
        })
        try:
            while True:
                await websocket.receive_text()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            await scope_subscription.close()
        return

    if watch is None:
        await emit_watch_frame({
            "type": "image_watch_unavailable",
            "data": {"reason": "native_watcher_failed"},
        })
        return
    try:
        subscription = await watch.subscribe(
            scope_key=location.scope_key,
            location_key=location.location_key,
            root=location.root,
            expected_generation=expected_generation,
            emit=emit_watch_frame,
        )
    except ImageWatcherUnavailable:
        await emit_watch_frame({
            "type": "image_watch_unavailable",
            "data": {"reason": "native_watcher_failed"},
        })
        return
    except ValueError:
        if await watch.current_generation(location.scope_key) != expected_generation:
            await websocket.close(code=4000, reason="image location changed")
            return
        await emit_watch_frame({
            "type": "image_watch_unavailable",
            "data": {"reason": "folder_unavailable"},
        })
        try:
            await websocket.close(code=4004, reason="image location unavailable")
        except RuntimeError:
            pass
        return

    await emit_watch_frame(subscription.ready_frame)
    try:
        while True:
            await websocket.receive_text()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await subscription.close()
