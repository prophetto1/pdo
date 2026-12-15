"""Project-private Skill Hub routes.

The catalog/version/installation shape is adapted from OpenAgents' private
WorkspaceSkill surface at
https://github.com/openagents-org/openagents/tree/4d8890c382ae0951ee29090ace8d292232099a3c
(Apache-2.0). Public registry and cross-user publishing are intentionally absent.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.auth.tenancy import ProjectContext, resolve_project_context
from app.stores.skills_db import SqlAlchemySkillStore


router = APIRouter(
    prefix="/api/o/{organization_public_id}/projects/{project_public_id}/skills",
    tags=["skills"],
)


class SkillCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, max_length=160)
    summary: str = Field(default="", max_length=4000)
    category: str = Field(default="custom", max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=50)
    content: str | None = Field(default=None, max_length=500_000)
    version: str | None = Field(default=None, max_length=64)
    changelog: str = Field(default="", max_length=20_000)


class SkillUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=4000)
    category: str | None = Field(default=None, max_length=80)
    tags: list[str] | None = Field(default=None, max_length=50)
    status: str | None = Field(default=None, pattern=r"^(active|archived)$")


class SkillVersionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=0, max_length=500_000)
    version: str | None = Field(default=None, max_length=64)
    changelog: str = Field(default="", max_length=20_000)


class SkillInstallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_public_id: str = Field(min_length=1, max_length=80)
    version_id: str | None = Field(default=None, max_length=80)


def _skill_store(request: Request) -> SqlAlchemySkillStore:
    store = getattr(request.app.state, "skill_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Skill store is not configured",
        )
    return store


def _bad_request(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("")
def list_skills(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
    search: str | None = None,
    category: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    items = _skill_store(request).list_skills(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        search=search,
        category=category,
        limit=limit,
        offset=offset,
    )
    return {"items": items, "limit": limit, "offset": offset}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_skill(
    request: Request,
    payload: SkillCreateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    try:
        return _skill_store(request).create_skill(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            created_by_user_id=ctx.user_id,
            name=payload.name,
            slug=payload.slug,
            summary=payload.summary,
            category=payload.category,
            tags=payload.tags,
            content=payload.content,
            version=payload.version,
            changelog=payload.changelog,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc


@router.get("/{skill_id}")
def get_skill(
    request: Request,
    skill_id: uuid.UUID,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    skill = _skill_store(request).get_skill(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        skill_id=skill_id,
    )
    if skill is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Skill not found")
    return skill


@router.patch("/{skill_id}")
def update_skill(
    request: Request,
    skill_id: uuid.UUID,
    payload: SkillUpdateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    try:
        skill = _skill_store(request).update_skill(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            skill_id=skill_id,
            updates=payload.model_dump(exclude_unset=True),
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    if skill is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Skill not found")
    return skill


@router.delete("/{skill_id}")
def archive_skill(
    request: Request,
    skill_id: uuid.UUID,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    try:
        skill = _skill_store(request).update_skill(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            skill_id=skill_id,
            updates={"status": "archived"},
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    if skill is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Skill not found")
    return {"id": str(skill_id), "archived": True}


@router.get("/{skill_id}/versions")
def list_skill_versions(
    request: Request,
    skill_id: uuid.UUID,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    skill = _skill_store(request).get_skill(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        skill_id=skill_id,
    )
    if skill is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Skill not found")
    return {"items": skill["versions"]}


@router.post("/{skill_id}/versions", status_code=status.HTTP_201_CREATED)
def create_skill_version(
    request: Request,
    skill_id: uuid.UUID,
    payload: SkillVersionCreateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    try:
        version = _skill_store(request).add_version(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            skill_id=skill_id,
            created_by_user_id=ctx.user_id,
            content=payload.content,
            version=payload.version,
            changelog=payload.changelog,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    if version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Skill not found")
    return version


@router.post("/{skill_id}/install", status_code=status.HTTP_201_CREATED)
def install_skill(
    request: Request,
    skill_id: uuid.UUID,
    payload: SkillInstallRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    try:
        installation = _skill_store(request).install_skill(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            skill_id=skill_id,
            agent_public_id=payload.agent_public_id,
            installed_by_user_id=ctx.user_id,
            version_id=payload.version_id,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    if installation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Skill not found")
    return installation


@router.delete("/{skill_id}/install/{agent_public_id}")
def uninstall_skill(
    request: Request,
    skill_id: uuid.UUID,
    agent_public_id: str,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    deleted = _skill_store(request).uninstall_skill(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
        skill_id=skill_id,
        agent_public_id=agent_public_id,
    )
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Skill installation not found",
        )
    return {"skill_id": str(skill_id), "agent_public_id": agent_public_id, "uninstalled": True}
