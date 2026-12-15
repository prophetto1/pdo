"""Owner-managed organization Test ID lifecycle."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.auth.passwords import hash_password
from app.auth.tenancy import OrganizationContext, resolve_organization_context
from app.stores.identity_db import TestIdConflict


router = APIRouter(tags=["test-ids"])


class TestIdCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=12, max_length=200)
    role: Literal["owner", "admin", "member"] = "member"

    @field_validator("email")
    @classmethod
    def _email_shape(cls, value: str) -> str:
        candidate = value.strip()
        local, _, domain = candidate.partition("@")
        if not local or not domain or " " in candidate:
            raise ValueError("not a valid email address")
        return candidate


class TestIdUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["active", "inactive"]


def _require_owner(ctx: OrganizationContext) -> None:
    if ctx.membership_role != "owner":
        raise HTTPException(status_code=403, detail="only owners can manage Test IDs")


def _store(request: Request):
    store = getattr(request.app.state, "identity_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")
    return store


@router.get("/api/o/{organization_public_id}/test-ids")
def list_test_ids(
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, list[dict[str, Any]]]:
    _require_owner(ctx)
    return {"items": _store(request).list_test_ids(organization_id=ctx.organization_id)}


@router.post(
    "/api/o/{organization_public_id}/test-ids",
    status_code=status.HTTP_201_CREATED,
)
def create_test_id(
    payload: TestIdCreateRequest,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, Any]:
    _require_owner(ctx)
    try:
        return _store(request).create_test_id(
            organization_id=ctx.organization_id,
            created_by_user_id=ctx.user_id,
            email=payload.email,
            display_name=payload.display_name,
            password_hash=hash_password(payload.password),
            role=payload.role,
        )
    except TestIdConflict as exc:
        raise HTTPException(
            status_code=409,
            detail="Test ID conflicts with existing organization data",
        ) from exc


@router.patch("/api/o/{organization_public_id}/test-ids/{test_id_public_id}")
def update_test_id(
    test_id_public_id: Annotated[str, Path(
        min_length=24,
        max_length=24,
        pattern=r"^tid_[a-z0-9]{20}$",
    )],
    payload: TestIdUpdateRequest,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, Any]:
    _require_owner(ctx)
    try:
        item = _store(request).set_test_id_status(
            organization_id=ctx.organization_id,
            test_id_public_id=test_id_public_id,
            status=payload.status,
        )
    except (ValueError, TypeError):
        item = None
    if item is None:
        raise HTTPException(status_code=404, detail="not found")
    return item


@router.delete(
    "/api/o/{organization_public_id}/test-ids/{test_id_public_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_test_id(
    test_id_public_id: Annotated[str, Path(
        min_length=24,
        max_length=24,
        pattern=r"^tid_[a-z0-9]{20}$",
    )],
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> Response:
    _require_owner(ctx)
    try:
        deleted = _store(request).delete_test_id(
            organization_id=ctx.organization_id,
            test_id_public_id=test_id_public_id,
        )
    except TestIdConflict as exc:
        raise HTTPException(
            status_code=409,
            detail="Test ID cannot be deleted while it owns or belongs to other data",
        ) from exc
    except (ValueError, TypeError):
        deleted = False
    if not deleted:
        raise HTTPException(status_code=404, detail="not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
