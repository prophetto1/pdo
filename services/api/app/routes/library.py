"""Project-bound Library asset routes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
import logging
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.auth.tenancy import (
    ProjectContext,
    require_project_write_role,
    resolve_project_context,
)
from app.context import runtime_context
from app.object_storage import (
    ObjectStorageConfigError,
    PRESIGN_EXPIRES_SECONDS,
    create_object_storage,
    project_namespace_prefix,
    safe_object_filename,
)
from app.stores.library_db import SqlAlchemyLibraryStore
from app.stores.library_db import MAX_LIBRARY_UPLOAD_BYTES


log = logging.getLogger(__name__)
router = APIRouter(tags=["library"])
MAX_LIBRARY_UPLOAD_BATCH_FILES = 10
MAX_LIBRARY_CONTENT_BYTES = MAX_LIBRARY_UPLOAD_BYTES

# Narrow response MIME allowlist. The reservation's stored mime_type is a
# client-provided hint, so unknown values are served as octet-stream and only
# these raster types are ever inline; HTML/SVG and other active content stay
# attachments.
LIBRARY_RASTER_CONTENT_TYPES = frozenset({
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/bmp",
    "image/x-icon",
})
LIBRARY_SAFE_CONTENT_TYPES = LIBRARY_RASTER_CONTENT_TYPES | frozenset({
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/plain",
    "text/markdown",
    "text/csv",
    "text/tab-separated-values",
})


class LibraryUploadReservationRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(min_length=1, max_length=255)
    expected_bytes: int = Field(gt=0)
    source_type: str = Field(default="manual", min_length=1, max_length=40)
    source_chat_session_hash: str | None = Field(default=None, min_length=1, max_length=120)
    source_artifact_id: str | None = Field(default=None, max_length=160)


class LibraryUploadCompletionRequest(BaseModel):
    checksum_sha256: str | None = Field(default=None, min_length=64, max_length=64)


class LibraryUploadConfigResponse(BaseModel):
    max_file_bytes: int
    max_files_per_batch: int
    presign_expires_seconds: int
    accepted_mime_types: list[str]
    accepted_extensions: list[str]
    storage_kind: str


def _now() -> datetime:
    return datetime.now(UTC)


def _library_store(request: Request) -> SqlAlchemyLibraryStore:
    store = getattr(request.app.state, "library_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="library store is not configured")
    return store


def _object_storage(request: Request):
    storage = getattr(request.app.state, "object_storage", None)
    if storage is not None:
        return storage
    try:
        storage = create_object_storage(runtime_context.config or {})
    except ObjectStorageConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    request.app.state.object_storage = storage
    runtime_context.object_storage = storage
    return storage


def _log_library_upload_event(event_name: str, **details: Any) -> None:
    log.info(event_name, extra={"library_upload": details})


def _public_library_record(record: dict[str, Any], ctx: ProjectContext) -> dict[str, Any]:
    """Keep internal tenancy UUIDs behind the project routing boundary."""
    public = dict(record)
    for key in (
        "organization_id",
        "created_by_user_id",
        "bucket",
        "object_key",
        "source_chat_session_id",
        "source_message_id",
    ):
        public.pop(key, None)
    public["organization_public_id"] = ctx.organization_public_id
    public["project_id"] = ctx.project_public_id
    return public


def _belongs_to_project(record: dict[str, Any], ctx: ProjectContext) -> bool:
    return str(record.get("project_id") or "") == ctx.project_id


def _library_asset_content_type(record: dict[str, Any]) -> str:
    mime = str(record.get("mime_type") or "").split(";")[0].strip().lower()
    return mime if mime in LIBRARY_SAFE_CONTENT_TYPES else "application/octet-stream"


def _library_asset_content_disposition(filename: str, content_type: str) -> str:
    disposition = "inline" if content_type in LIBRARY_RASTER_CONTENT_TYPES else "attachment"
    name = str(filename or "file").rsplit("/", 1)[-1] or "file"
    ascii_fallback = "".join(
        ch if 32 <= ord(ch) < 127 and ch not in {'"', "\\"} else "_"
        for ch in name
    ) or "file"
    return f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


def _require_project_editor(request: Request, ctx: ProjectContext) -> None:
    require_project_write_role(request, ctx.project_membership_role)


@router.get(
    "/api/o/{organization_public_id}/projects/{project_public_id}/library/assets"
)
def list_library_assets(
    request: Request,
    category: str = Query(default="all", min_length=1, max_length=40),
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, list[dict[str, Any]]]:
    try:
        items = _library_store(request).list_assets(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            category=category,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"items": [_public_library_record(item, ctx) for item in items]}


@router.get(
    "/api/o/{organization_public_id}/projects/{project_public_id}/library/uploads/config",
    response_model=LibraryUploadConfigResponse,
)
def get_library_upload_config(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> LibraryUploadConfigResponse:
    storage = _object_storage(request)
    storage_kind = str(getattr(storage, "mode", "r2") or "r2")
    _log_library_upload_event(
        "library.upload.config.read",
        result="ok",
        status="available",
        max_file_bytes=MAX_LIBRARY_UPLOAD_BYTES,
        max_files_per_batch=MAX_LIBRARY_UPLOAD_BATCH_FILES,
        storage_kind=storage_kind,
    )
    return LibraryUploadConfigResponse(
        max_file_bytes=MAX_LIBRARY_UPLOAD_BYTES,
        max_files_per_batch=MAX_LIBRARY_UPLOAD_BATCH_FILES,
        presign_expires_seconds=PRESIGN_EXPIRES_SECONDS,
        accepted_mime_types=[],
        accepted_extensions=[],
        storage_kind=storage_kind,
    )


@router.post(
    "/api/o/{organization_public_id}/projects/{project_public_id}/library/uploads",
    status_code=status.HTTP_201_CREATED,
)
def reserve_library_upload(
    payload: LibraryUploadReservationRequest,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    _require_project_editor(request, ctx)
    library_store = _library_store(request)
    storage = _object_storage(request)
    reservation_id = uuid.uuid4()
    object_key = storage.build_key(
        project_namespace_prefix(ctx.organization_id, ctx.project_public_id),
        "files",
        str(reservation_id),
        safe_object_filename(payload.filename),
    )
    expires_at = _now() + timedelta(seconds=PRESIGN_EXPIRES_SECONDS)
    try:
        reservation = library_store.create_upload_reservation(
            reservation_id=reservation_id,
            organization_id=ctx.organization_id,
            created_by_user_id=ctx.user_id,
            filename=payload.filename,
            mime_type=payload.mime_type,
            expected_bytes=payload.expected_bytes,
            bucket=getattr(storage, "bucket", "r2"),
            object_key=object_key,
            expires_at=expires_at,
            project_id=ctx.project_id,
            source_type=payload.source_type,
            source_chat_session_id=None,
            source_chat_session_hash=payload.source_chat_session_hash,
            source_message_id=None,
            source_artifact_id=payload.source_artifact_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    upload = storage.upload_target(object_key, payload.mime_type)
    _log_library_upload_event(
        "library.upload.reserve.created",
        result="ok",
        status=reservation["status"],
        source_type=reservation["source_type"],
        has_project_id=reservation["project_id"] is not None,
        expected_bytes=reservation["expected_bytes"],
        storage_kind=str(getattr(storage, "mode", "r2") or "r2"),
    )
    return {
        **_public_library_record(reservation, ctx),
        "upload": {
            "url": upload.url,
            "method": upload.method,
            "headers": upload.headers,
            "kind": upload.kind,
        },
    }


@router.post(
    "/api/o/{organization_public_id}/projects/{project_public_id}"
    "/library/uploads/{reservation_id}/complete"
)
def complete_library_upload(
    reservation_id: str,
    payload: LibraryUploadCompletionRequest,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    _require_project_editor(request, ctx)
    library_store = _library_store(request)
    storage = _object_storage(request)
    reservation = library_store.get_upload_reservation(
        organization_id=ctx.organization_id,
        reservation_id=reservation_id,
    )
    if reservation is None or not _belongs_to_project(reservation, ctx):
        raise HTTPException(status_code=404, detail="upload reservation not found")
    stat = storage.head_object(reservation["object_key"])
    if stat is None:
        raise HTTPException(status_code=400, detail="uploaded object not found in storage")
    try:
        asset = library_store.complete_upload(
            organization_id=ctx.organization_id,
            reservation_id=reservation_id,
            byte_size=stat.byte_size,
            checksum_sha256=payload.checksum_sha256,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if asset is None:
        raise HTTPException(status_code=404, detail="upload reservation not found")
    _log_library_upload_event(
        "library.upload.complete.succeeded",
        result="ok",
        status=asset["status"],
        source_type=asset["source_type"],
        has_project_id=asset["project_id"] is not None,
        actual_bytes=asset["byte_size"],
        storage_kind=str(getattr(storage, "mode", "r2") or "r2"),
    )
    return {"asset": _public_library_record(asset, ctx)}


@router.delete(
    "/api/o/{organization_public_id}/projects/{project_public_id}"
    "/library/uploads/{reservation_id}"
)
def cancel_library_upload(
    reservation_id: str,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    _require_project_editor(request, ctx)
    library_store = _library_store(request)
    storage = _object_storage(request)
    existing = library_store.get_upload_reservation(
        organization_id=ctx.organization_id,
        reservation_id=reservation_id,
    )
    if existing is None or not _belongs_to_project(existing, ctx):
        raise HTTPException(status_code=404, detail="upload reservation not found")
    try:
        reservation = library_store.cancel_upload(
            organization_id=ctx.organization_id,
            reservation_id=reservation_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if reservation is None:
        raise HTTPException(status_code=404, detail="upload reservation not found")
    storage.delete_object(reservation["object_key"])
    _log_library_upload_event(
        "library.upload.cancel.succeeded",
        result="ok",
        status=reservation["status"],
        source_type=reservation["source_type"],
        has_project_id=reservation["project_id"] is not None,
        expected_bytes=reservation["expected_bytes"],
        storage_kind=str(getattr(storage, "mode", "r2") or "r2"),
    )
    return {"reservation_id": reservation["reservation_id"], "status": reservation["status"]}


@router.get(
    "/api/o/{organization_public_id}/projects/{project_public_id}"
    "/library/assets/{asset_id}/content"
)
def get_library_asset_content(
    asset_id: str,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> Response:
    """Stream-ready, bounded read of one ready project asset's bytes.

    Authorization resolves the project context before any storage access. The
    recorded and observed sizes are both capped before reading, and the storage
    seam's bounded read enforces the cap on the actual object body so a
    concurrent growth cannot force an unbounded buffer.
    """
    try:
        asset = _library_store(request).get_asset(
            organization_id=ctx.organization_id,
            asset_id=asset_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="library asset not found") from exc
    if asset is None or not _belongs_to_project(asset, ctx):
        raise HTTPException(status_code=404, detail="library asset not found")

    expected_bytes = int(asset.get("byte_size") or 0)
    if expected_bytes <= 0 or expected_bytes > MAX_LIBRARY_CONTENT_BYTES:
        raise HTTPException(status_code=413, detail="library asset content is too large to read")

    storage = _object_storage(request)
    object_key = asset["object_key"]
    stat = storage.head_object(object_key)
    if stat is None:
        raise HTTPException(status_code=404, detail="library asset content not found")
    if stat.byte_size != expected_bytes:
        raise HTTPException(
            status_code=409,
            detail="library asset size does not match stored metadata",
        )
    if stat.byte_size > MAX_LIBRARY_CONTENT_BYTES:
        raise HTTPException(status_code=413, detail="library asset content is too large to read")

    try:
        data = storage.read_object_bounded(object_key, MAX_LIBRARY_CONTENT_BYTES)
    except OverflowError as exc:
        raise HTTPException(
            status_code=413,
            detail="library asset content is too large to read",
        ) from exc
    if data is None:
        raise HTTPException(status_code=404, detail="library asset content not found")
    if len(data) != expected_bytes:
        raise HTTPException(
            status_code=409,
            detail="library asset size does not match stored metadata",
        )

    content_type = _library_asset_content_type(asset)
    filename = str(asset.get("filename") or "file")
    _log_library_upload_event(
        "library.asset.content.read",
        result="ok",
        status=asset["status"],
        source_type=asset["source_type"],
        has_project_id=asset["project_id"] is not None,
        actual_bytes=len(data),
        storage_kind=str(getattr(storage, "mode", "r2") or "r2"),
    )
    return Response(
        content=data,
        media_type=content_type,
        headers={
            "Content-Disposition": _library_asset_content_disposition(filename, content_type),
            "Content-Length": str(len(data)),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.post(
    "/api/o/{organization_public_id}/projects/{project_public_id}"
    "/library/assets/{asset_id}/download-url"
)
def create_library_asset_download_url(
    asset_id: str,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    asset = _library_store(request).get_asset(
        organization_id=ctx.organization_id,
        asset_id=asset_id,
    )
    if asset is None or not _belongs_to_project(asset, ctx):
        raise HTTPException(status_code=404, detail="library asset not found")
    storage = _object_storage(request)
    return {
        "download_url": storage.download_url(asset["object_key"], asset["filename"]),
        "filename": asset["filename"],
        "mime_type": asset["mime_type"],
        "byte_size": asset["byte_size"],
        "expires_in_seconds": PRESIGN_EXPIRES_SECONDS,
    }
