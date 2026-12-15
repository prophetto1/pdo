"""Issue browser grants and redeem them through the PDO Tasker authority bridge."""

import hmac
import os
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.auth.deps import current_session
from app.auth.tenancy import ProjectContext, resolve_project_read_context
from app.routes.library import create_library_asset_download_url

router = APIRouter()


class MintedCode(BaseModel):
    authorization_code: str
    expires_at: datetime


class RedeemCode(BaseModel):
    authorization_code: str = Field(pattern=r"^pdotac_[A-Za-z0-9_-]{43}$")


class TaskerContext(BaseModel):
    user_id: UUID
    organization_internal_id: UUID
    organization_public_id: str
    project_internal_id: UUID
    project_public_id: str
    membership_role: str
    credential_id: UUID


def _bridge_secret() -> str:
    secret = os.environ.get("PDO_TASKER_BRIDGE_SECRET", "")
    if len(secret) < 32:
        raise HTTPException(503, "Tasks are unavailable")
    return secret


def _require_tasker_service(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = f"Bearer {_bridge_secret()}"
    if not authorization or not hmac.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(401, "Tasker service credential is required")


@router.post(
    "/api/o/{organization_public_id}/projects/{project_public_id}/tasker/authorization-codes",
    response_model=MintedCode,
    status_code=201,
)
def mint_authorization_code(
    request: Request,
    response: Response,
    context: Annotated[ProjectContext, Depends(resolve_project_read_context)],
    session: Annotated[dict, Depends(current_session)],
):
    _bridge_secret()
    code = request.app.state.tasker_authority_store.mint(context, session["id"])
    if code is None:
        raise HTTPException(404, "not found")
    response.headers["Cache-Control"] = "no-store"
    return code


@router.post(
    "/api/tasker/authorization-codes/redeem",
    response_model=TaskerContext,
    dependencies=[Depends(_require_tasker_service)],
)
def redeem_authorization_code(payload: RedeemCode, request: Request, response: Response):
    context = request.app.state.tasker_authority_store.redeem(payload.authorization_code)
    if context is None:
        raise HTTPException(401, "Tasker authorization code is invalid or expired")
    response.headers["Cache-Control"] = "no-store"
    return context


@router.get("/api/o/{organization_public_id}/projects/{project_public_id}/tasker/members")
def tasker_project_members(
    request: Request,
    response: Response,
    context: Annotated[ProjectContext, Depends(resolve_project_read_context)],
):
    _bridge_secret()
    response.headers["Cache-Control"] = "private, no-store"
    return {"items": request.app.state.tasker_authority_store.list_members(context)}


@router.get("/api/o/{organization_public_id}/projects/{project_public_id}/tasker/assets/{asset_id}")
def download_tasker_asset(
    asset_id: str,
    request: Request,
    context: Annotated[ProjectContext, Depends(resolve_project_read_context)],
):
    _bridge_secret()
    url = create_library_asset_download_url(asset_id, request, context)["download_url"]
    return RedirectResponse(url, headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})


@router.get(
    "/api/tasker/authority/ready",
    dependencies=[Depends(_require_tasker_service)],
)
def tasker_authority_ready():
    return {"status": "ok"}
