"""Project-scoped, read-only customization metadata from the attached ``.pdo``."""

from __future__ import annotations

from typing import Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.auth.tenancy import ProjectContext, resolve_project_context
from app.pdo_customizations import (
    ProjectCustomizationItem as DiscoveredCustomizationItem,
    ProjectCustomizationSection as DiscoveredCustomizationSection,
    read_project_customization_section,
    read_project_customization_sections,
)
from app.pdo_repository import PdoRepositoryError, read_pdo_repository_identity


CustomizationSection = Literal[
    "overview",
    "agents",
    "skills",
    "instructions",
    "memory",
    "hooks",
    "mcp",
    "plugins",
    "tools",
    "harness",
]
CustomizationOrigin = Literal["pdo-agent", "pdo-project", "agent-declaration"]


class ProjectCustomizationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    description: str
    group: str
    origin: CustomizationOrigin
    relative_path: str | None = None
    agent_public_ids: list[str] = Field(default_factory=list)


class ProjectCustomizationSectionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: CustomizationSection
    label: str
    count: int
    supported: bool
    can_create: bool
    can_update: bool
    can_delete: bool
    message: str | None = None


class ProjectCustomizationSectionResponse(ProjectCustomizationSectionSummary):
    organization_public_id: str
    project_public_id: str
    items: list[ProjectCustomizationItem] = Field(default_factory=list)


class ProjectCustomizationIndexResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_public_id: str
    project_public_id: str
    sections: list[ProjectCustomizationSectionSummary]


router = APIRouter(
    prefix="/api/o/{organization_public_id}/projects/{project_public_id}/customizations",
    tags=["project-customizations"],
)


def _repository_store(request: Request):
    store = getattr(request.app.state, "repository_catalog_store", None)
    if store is None:
        raise HTTPException(
            status_code=503,
            detail="repository catalog store is not configured",
        )
    return store


def _require_local_runtime(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(
            status_code=403,
            detail="project customization operations require the loopback runtime",
        )


def _project_repository_root(request: Request, ctx: ProjectContext) -> str:
    repository_paths = _repository_store(request).list_project_repository_paths(
        ctx.organization_id
    )
    repository_root = repository_paths.get(str(ctx.project_id))
    if not repository_root:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "pdo_repository_not_attached",
                "message": "project has no available attached local repository",
            },
        )
    return repository_root


def _require_repository_scope(repository_root: str, ctx: ProjectContext) -> None:
    identity = read_pdo_repository_identity(repository_root)
    if identity is None:
        return
    if identity != (ctx.organization_public_id, ctx.project_public_id):
        raise PdoRepositoryError(
            "pdo_project_binding_mismatch",
            "The repository PDO manifest is incompatible.",
        )


def _raise_pdo_error(exc: PdoRepositoryError) -> NoReturn:
    status_code = 404 if exc.code == "pdo_customization_section_not_found" else 409
    raise HTTPException(
        status_code=status_code,
        detail={"code": exc.code, "message": exc.detail},
    ) from exc


def _public_item(item: DiscoveredCustomizationItem) -> ProjectCustomizationItem:
    return ProjectCustomizationItem(
        id=item.id,
        name=item.name,
        description=item.description,
        group=item.group,
        origin=item.origin,
        relative_path=item.relative_path,
        agent_public_ids=list(item.agent_public_ids),
    )


def _public_summary(
    section: DiscoveredCustomizationSection,
) -> ProjectCustomizationSectionSummary:
    return ProjectCustomizationSectionSummary(
        id=section.id,
        label=section.label,
        count=section.count,
        supported=section.supported,
        can_create=section.can_create,
        can_update=section.can_update,
        can_delete=section.can_delete,
        message=section.message,
    )


@router.get("", response_model=ProjectCustomizationIndexResponse)
def list_project_customizations(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> ProjectCustomizationIndexResponse:
    _require_local_runtime(request)
    repository_root = _project_repository_root(request, ctx)
    try:
        _require_repository_scope(repository_root, ctx)
        sections = read_project_customization_sections(repository_root)
    except PdoRepositoryError as exc:
        _raise_pdo_error(exc)
    return ProjectCustomizationIndexResponse(
        organization_public_id=ctx.organization_public_id,
        project_public_id=ctx.project_public_id,
        sections=[_public_summary(section) for section in sections],
    )


@router.get("/{section}", response_model=ProjectCustomizationSectionResponse)
def get_project_customization_section(
    section: str,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> ProjectCustomizationSectionResponse:
    _require_local_runtime(request)
    repository_root = _project_repository_root(request, ctx)
    try:
        _require_repository_scope(repository_root, ctx)
        discovered = read_project_customization_section(repository_root, section)
    except PdoRepositoryError as exc:
        _raise_pdo_error(exc)
    summary = _public_summary(discovered)
    return ProjectCustomizationSectionResponse(
        **summary.model_dump(),
        organization_public_id=ctx.organization_public_id,
        project_public_id=ctx.project_public_id,
        items=[_public_item(item) for item in discovered.items],
    )
