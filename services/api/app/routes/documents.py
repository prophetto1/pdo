"""Authenticated PDO capability endpoint for the Papra Documents service."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.auth.session_transport import verify_csrf
from app.auth.tenancy import ProjectContext, resolve_project_context
from app.documents_capabilities import (
    DocumentsCapabilityAuthorizationError,
    DocumentsCapabilityConfigurationError,
    DocumentsCapabilitySettings,
    issue_documents_capability,
)


router = APIRouter(tags=["documents"])


class DocumentsCapabilityRequest(BaseModel):
    operations: list[str] = Field(min_length=1, max_length=7)


def _error(status_code: int, code: str, message: str, *, retryable: bool) -> JSONResponse:
    return JSONResponse(
        {"code": code, "message": message, "retryable": retryable},
        status_code=status_code,
        headers={"Cache-Control": "private, no-store", "Vary": "Cookie"},
    )


@router.post(
    "/api/o/{organization_public_id}/projects/{project_public_id}/documents/capability"
)
def create_documents_capability(
    payload: DocumentsCapabilityRequest,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    verify_csrf(request)
    configured = getattr(request.app.state, "documents_capability_settings", None)
    try:
        settings = (
            configured
            if isinstance(configured, DocumentsCapabilitySettings)
            else DocumentsCapabilitySettings.from_environment()
        )
        capability = issue_documents_capability(
            context=ctx,
            requested_operations=payload.operations,
            settings=settings,
        )
    except DocumentsCapabilityAuthorizationError:
        return _error(
            403,
            "documents.operation_not_authorized",
            "The requested Documents operation is not authorized for this project role.",
            retryable=False,
        )
    except DocumentsCapabilityConfigurationError:
        return _error(
            503,
            "documents.service_unavailable",
            "Documents is not available because its secure service boundary is not configured.",
            retryable=True,
        )

    expires_at = datetime.fromtimestamp(
        capability.expires_at_epoch_seconds, tz=UTC
    ).isoformat().replace("+00:00", "Z")
    return JSONResponse(
        {
            "token": capability.token,
            "token_type": "Bearer",
            "expires_at": expires_at,
            "operations": list(capability.operations),
        },
        headers={"Cache-Control": "private, no-store", "Vary": "Cookie"},
    )
