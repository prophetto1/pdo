"""Loopback-only platform-operator control for the PDO local environment."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.auth.local_runtime import require_local_runtime_session
from app.auth.session_transport import verify_csrf
from app.local_response_capture import ResponseCaptureError, ResponseCaptureService


router = APIRouter(tags=["local-environment"])


class ResponseCaptureUpdate(BaseModel):
    """Browser-controlled settings; the transcript source is server-owned."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    enabled: bool
    minimum_final_lines: int = Field(ge=1, le=10_000)
    destination: str = Field(min_length=1, max_length=4096)


def _require_loopback_runtime(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "loopback_runtime_required",
                "message": "Local environment control requires the loopback runtime.",
            },
        )


def _service(request: Request) -> ResponseCaptureService:
    configured = getattr(request.app.state, "local_response_capture_service", None)
    if configured is not None:
        return configured
    return ResponseCaptureService()


def _domain_error(exc: ResponseCaptureError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": exc.message},
    )


@router.get("/api/local-runtime/local-environment/response-capture")
def get_response_capture_status(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
) -> dict[str, Any]:
    _require_loopback_runtime(request)
    try:
        return _service(request).status()
    except ResponseCaptureError as exc:
        raise _domain_error(exc) from exc


@router.put("/api/local-runtime/local-environment/response-capture")
def update_response_capture_settings(
    request: Request,
    body: ResponseCaptureUpdate,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
) -> dict[str, Any]:
    _require_loopback_runtime(request)
    verify_csrf(request)
    try:
        return _service(request).save_settings(
            enabled=body.enabled,
            minimum_final_lines=body.minimum_final_lines,
            destination=body.destination,
        )
    except ResponseCaptureError as exc:
        raise _domain_error(exc) from exc


@router.post("/api/local-runtime/local-environment/response-capture/run")
async def run_response_capture(
    request: Request,
    _operator_session: dict[str, Any] = Depends(require_local_runtime_session),
) -> dict[str, Any]:
    _require_loopback_runtime(request)
    verify_csrf(request)
    try:
        return await run_in_threadpool(_service(request).capture)
    except ResponseCaptureError as exc:
        raise _domain_error(exc) from exc
