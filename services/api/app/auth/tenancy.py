"""Fail-closed Organization -> Project authorization contexts."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from app.auth.deps import current_session


NOT_FOUND = HTTPException(status_code=404, detail="not found")

# Every user-session authorization seam calls this one helper instead of
# carrying its own rule. Allow-list, not deny-list: an unknown or future role
# cannot write by default (Lia refuses anything outside owner/editor).
PROJECT_WRITE_ROLES = frozenset({"owner", "editor"})
READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
WRITE_DENIED = "project write access denied"


def require_project_writer(project_role: str) -> None:
    if str(project_role or "") not in PROJECT_WRITE_ROLES:
        raise HTTPException(status_code=403, detail=WRITE_DENIED)


def require_project_write_role(request: Request, project_role: str) -> None:
    if request.method.upper() not in READ_ONLY_METHODS:
        require_project_writer(project_role)


class OrganizationContext(BaseModel):
    user_id: str
    organization_id: str
    organization_public_id: str
    organization_membership_id: str
    membership_role: Literal["owner", "admin", "member"]


class ProjectContext(BaseModel):
    user_id: str
    organization_id: str
    organization_public_id: str
    organization_membership_id: str
    organization_membership_role: Literal["owner", "admin", "member"]
    project_id: str
    project_public_id: str
    project_membership_id: str
    project_membership_role: Literal["owner", "editor", "viewer"]


def resolve_organization_context(
    organization_public_id: str,
    request: Request,
    session: dict[str, Any] = Depends(current_session),
) -> OrganizationContext:
    store = request.app.state.identity_store
    organization = store.get_organization_by_public_id(organization_public_id)
    if organization is None or organization.get("status") != "active":
        raise NOT_FOUND
    membership = store.get_membership(
        organization_id=organization["id"],
        user_id=session["user_id"],
    )
    if membership is None or membership.get("status") != "active":
        raise NOT_FOUND
    return OrganizationContext(
        user_id=session["user_id"],
        organization_id=organization["id"],
        organization_public_id=organization["public_id"],
        organization_membership_id=membership["id"],
        membership_role=membership["role"],
    )


def resolve_project_read_context(
    project_public_id: str,
    request: Request,
    organization: OrganizationContext = Depends(resolve_organization_context),
) -> ProjectContext:
    store = request.app.state.identity_store
    project = store.get_project_by_public_id(
        organization_id=organization.organization_id,
        project_public_id=project_public_id,
    )
    if project is None:
        raise NOT_FOUND
    membership = store.get_project_membership(
        organization_id=organization.organization_id,
        project_id=project["id"],
        user_id=organization.user_id,
    )
    if membership is None or membership.get("status") != "active":
        raise NOT_FOUND
    return ProjectContext(
        user_id=organization.user_id,
        organization_id=organization.organization_id,
        organization_public_id=organization.organization_public_id,
        organization_membership_id=organization.organization_membership_id,
        organization_membership_role=organization.membership_role,
        project_id=project["id"],
        project_public_id=project["project_public_id"],
        project_membership_id=membership["id"],
        project_membership_role=membership["role"],
    )


def resolve_project_context(
    project_public_id: str,
    request: Request,
    organization: OrganizationContext = Depends(resolve_organization_context),
) -> ProjectContext:
    context = resolve_project_read_context(project_public_id, request, organization)
    require_project_write_role(request, context.project_membership_role)
    return context


def organization_scoped(query, model, ctx: OrganizationContext | ProjectContext):
    """Append the authorized organization filter to a SQLAlchemy query."""
    return query.where(model.organization_id == uuid.UUID(ctx.organization_id))


def project_scoped(query, model, ctx: ProjectContext):
    """Append both authorized organization and project filters."""
    return query.where(
        model.organization_id == uuid.UUID(ctx.organization_id),
        model.project_id == uuid.UUID(ctx.project_id),
    )
