"""Canonical Organization -> Project routes."""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError

from app.auth.tenancy import (
    OrganizationContext,
    ProjectContext,
    require_project_write_role,
    resolve_organization_context,
    resolve_project_context,
)
from app.pdo_repository import (
    PdoRepositoryError,
    REPOSITORY_SCHEMA_VERSION,
    inspect_pdo_repository,
)
from app.auth.local_runtime import is_local_runtime_request
from app.object_storage import (
    ObjectStorageConfigError,
    ensure_project_identity,
    object_storage_for_request,
    provision_project_namespace,
)
from app.project_lifecycle import (
    ProjectFolderLifecycleService,
    ProjectLifecycleError,
    reconcile_project_repository_agents,
)
from app.stores.identity_db import ProjectHasAgents
from app.stores.repository_catalog_db import RepositoryAttachmentCommitError


router = APIRouter(tags=["projects"])
log = logging.getLogger(__name__)


class ProjectCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)
    goals: str = Field(default="", max_length=4000)
    local_path: str = Field(min_length=1, max_length=1024)
    expected_operation: Literal[
        "create", "open", "reconnect", "initialize", "repair", "adopt"
    ]
    expected_project_id: str | None = Field(default=None, min_length=1, max_length=64)
    plan_token: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class ProjectFolderPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_path: str = Field(min_length=1, max_length=1024)
    expected_project_id: str | None = Field(default=None, min_length=1, max_length=64)


class ProjectFolderPlanProjectResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    name: str
    status: str


class ProjectFolderPlanPdoResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ready", "uninitialized", "invalid"]
    error_code: str | None
    organization_public_id: str | None
    project_public_id: str | None


class ProjectFolderPlanResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    operation: Literal[
        "create", "open", "reconnect", "initialize", "repair", "adopt", "blocked"
    ]
    allowed: bool
    restore_access: bool
    reason_code: str | None
    message: str
    project: ProjectFolderPlanProjectResponse | None
    selected_path: str
    previous_path: str | None
    root_object_identity: str
    claim_id: str | None
    claim_attempt_version: int | None
    pdo: ProjectFolderPlanPdoResponse
    plan_token: str


class ProjectUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)


class ProjectPdoStateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ready", "uninitialized", "invalid", "unattached", "unavailable"]
    initialized: bool
    schema_version: int | str | None
    agent_count: int
    error_code: str | None


class InitialRoomResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_hash: str
    url: str


class ProjectResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    project_id: str
    name: str
    description: str
    goals: str
    status: str
    working_location: str | None = None
    is_default: bool
    sort_order: int
    chat_count: int
    asset_count: int
    membership_role: str | None
    local_path: str | None
    pdo: ProjectPdoStateResponse | None
    created_at: str
    updated_at: str
    archived_at: str | None


class ProjectListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ProjectResponse]


class ProjectCloudCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=4000)
    goals: str = Field(default="", max_length=4000)


class CloudProjectResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    project_id: str
    name: str
    description: str
    goals: str
    status: str
    working_location: Literal["cloud"]
    membership_role: str
    local_path: None = None
    namespace_keys: list[str]
    created_at: str
    updated_at: str


class RepositoryContinuityResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preserved: bool
    previous_path: str | None
    current_path: str


class ProjectInitializationResponse(ProjectResponse):
    pdo: ProjectPdoStateResponse
    initial_room: InitialRoomResponse
    operation: Literal[
        "created", "opened", "reconnected", "initialized", "repaired", "adopted"
    ]
    access_restored: bool
    repository_continuity: RepositoryContinuityResponse


def _identity_store(request: Request):
    store = getattr(request.app.state, "identity_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")
    return store


def _library_store(request: Request):
    store = getattr(request.app.state, "library_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="library store is not configured")
    return store


def _repository_store(request: Request):
    store = getattr(request.app.state, "repository_catalog_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="repository catalog is not configured")
    return store


def _agent_store(request: Request):
    store = getattr(request.app.state, "agent_definition_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="agent definition store is not configured")
    return store


def _project_lifecycle_service(request: Request) -> ProjectFolderLifecycleService:
    return ProjectFolderLifecycleService(
        identity_store=_identity_store(request),
        repository_store=_repository_store(request),
        reconcile_agents=lambda **kwargs: reconcile_project_repository_agents(
            agent_store=_agent_store(request),
            provider_connection_resolver=getattr(
                request.app.state,
                "provider_connection_resolver",
                None,
            ),
            **kwargs,
        ),
    )


def _require_local_runtime(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(
            status_code=403,
            detail="project filesystem control requires the loopback runtime",
        )


def _require_project_creator(ctx: OrganizationContext) -> None:
    """Project creation is an organization owner/admin capability."""
    if ctx.membership_role not in ("owner", "admin"):
        raise HTTPException(
            status_code=403,
            detail="project creation requires an organization owner or admin",
        )


def _require_project_editor(request: Request, ctx: ProjectContext) -> None:
    """Project control-plane changes run the shared write allow-list."""
    require_project_write_role(request, ctx.project_membership_role)


def _public_project(project: dict[str, Any]) -> dict[str, Any]:
    public_id = project["project_public_id"]
    return {
        "id": public_id,
        "project_id": public_id,
        "name": project["name"],
        "description": project["description"],
        "goals": project["goals"],
        "status": project["status"],
        "working_location": project.get("working_location"),
        "is_default": project["is_default"],
        "sort_order": project["sort_order"],
        "chat_count": int(project.get("chat_count") or 0),
        "asset_count": int(project.get("asset_count") or 0),
        "membership_role": project.get("membership_role"),
        "local_path": project.get("local_path"),
        "pdo": project.get("pdo"),
        "created_at": project["created_at"],
        "updated_at": project["updated_at"],
        "archived_at": project.get("archived_at"),
    }


def _pdo_summary(local_path: str | None, *, is_bound: bool = False) -> dict[str, Any]:
    if not local_path:
        return {
            "status": "unavailable" if is_bound else "unattached",
            "initialized": False,
            "schema_version": None,
            "agent_count": 0,
            "error_code": (
                "pdo_repository_unavailable"
                if is_bound
                else "pdo_repository_not_attached"
            ),
        }
    inspection = inspect_pdo_repository(local_path)
    return {
        "status": inspection.status,
        "initialized": inspection.status == "ready",
        "schema_version": (
            REPOSITORY_SCHEMA_VERSION if inspection.status == "ready" else None
        ),
        "agent_count": inspection.agent_count,
        "error_code": inspection.error_code,
    }


def _raise_attachment_http_error(exc: Exception) -> None:
    if isinstance(exc, ProjectLifecycleError):
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    if isinstance(exc, PdoRepositoryError):
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    if isinstance(exc, (LookupError, ValueError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, RepositoryAttachmentCommitError):
        raise HTTPException(
            status_code=503,
            detail={
                "code": "repository_attachment_commit_failed",
                "message": (
                    "PDO could not confirm whether the project attachment committed. "
                    "Review the refreshed folder action to continue from durable state."
                ),
            },
        ) from exc
    if isinstance(exc, SQLAlchemyError):
        raise HTTPException(
            status_code=503,
            detail={
                "code": "project_lifecycle_database_failed",
                "message": (
                    "PDO could not complete the folder operation because project state "
                    "could not be read or written. No attachment outcome was confirmed. "
                    "Restore database readiness before trying again."
                ),
            },
        ) from exc
    raise exc


@router.get(
    "/api/o/{organization_public_id}/projects",
    response_model=ProjectListResponse,
)
def list_projects(
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, list[dict[str, Any]]]:
    identity_store = _identity_store(request)
    projects = identity_store.list_projects_for_user(
        organization_id=ctx.organization_id,
        user_id=ctx.user_id,
    )
    chat_counts = identity_store.count_chat_sessions_by_project(
        organization_id=ctx.organization_id
    )
    asset_counts = _library_store(request).count_assets_by_project(
        organization_id=ctx.organization_id
    )
    local_runtime_access = is_local_runtime_request(request)
    # Readiness is member-visible state. Resolve it from the server-owned binding
    # before redacting the sensitive host path from cloud clients.
    repository_states = _repository_store(request).list_project_repository_states(
        ctx.organization_id
    )
    for project in projects:
        internal_id = project["id"]
        repository_state = repository_states.get(internal_id)
        local_path = (
            repository_state.get("local_path") if repository_state is not None else None
        )
        bound_path = (
            repository_state.get("bound_path") if repository_state is not None else None
        )
        project["chat_count"] = chat_counts.get(internal_id, 0)
        project["asset_count"] = asset_counts.get(internal_id, 0)
        project["local_path"] = bound_path if local_runtime_access else None
        project["pdo"] = _pdo_summary(
            local_path,
            is_bound=repository_state is not None,
        )
    return {"items": [_public_project(project) for project in projects]}


@router.post(
    "/api/o/{organization_public_id}/projects/cloud",
    response_model=CloudProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_cloud_project(
    payload: ProjectCloudCreateRequest,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, Any]:
    """Create a project in the cloud with its R2 namespace.

    This is the normal project-creation path. The project row and the creator's
    owner membership are written first; the org-first R2 namespace is then
    materialized. Creation without the namespace is not success.
    """
    _require_project_creator(ctx)
    identity_store = _identity_store(request)
    project = identity_store.create_project(
        organization_id=ctx.organization_id,
        created_by_user_id=ctx.user_id,
        name=payload.name,
        description=payload.description,
        goals=payload.goals,
        working_location="cloud",
    )
    try:
        storage = object_storage_for_request(request)
        keys = provision_project_namespace(
            ctx.organization_id,
            project["project_public_id"],
            storage=storage,
        )
        ensure_project_identity(storage, ctx.organization_id, ctx.organization_public_id, project["project_public_id"])
    except Exception as exc:
        identity_store.delete_project(
            organization_id=ctx.organization_id,
            project_id=project["id"],
        )
        log.exception("cloud project namespace provisioning failed")
        if isinstance(exc, ObjectStorageConfigError):
            raise HTTPException(
                status_code=503,
                detail="object storage is required to create a cloud project",
            ) from exc
        raise HTTPException(
            status_code=503,
            detail="cloud project namespace provisioning failed",
        ) from exc

    return {
        "id": project["project_public_id"],
        "project_id": project["project_public_id"],
        "name": project["name"],
        "description": project["description"],
        "goals": project["goals"],
        "status": project["status"],
        "working_location": "cloud",
        "membership_role": "owner",
        "local_path": None,
        "namespace_keys": keys,
        "created_at": project["created_at"],
        "updated_at": project["updated_at"],
    }


@router.post(
    "/api/o/{organization_public_id}/projects/folder-plan",
    response_model=ProjectFolderPlanResponse,
)
def plan_project_folder(
    payload: ProjectFolderPlanRequest,
    request: Request,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, Any]:
    _require_project_creator(ctx)
    _require_local_runtime(request)
    try:
        return _project_lifecycle_service(request).plan(
            organization_id=ctx.organization_id,
            organization_public_id=ctx.organization_public_id,
            user_id=ctx.user_id,
            local_path=payload.local_path,
            expected_project_public_id=payload.expected_project_id,
        )
    except Exception as exc:
        _raise_attachment_http_error(exc)
        raise AssertionError("unreachable")


@router.post(
    "/api/o/{organization_public_id}/projects",
    response_model=ProjectInitializationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_project(
    payload: ProjectCreateRequest,
    request: Request,
    response: Response,
    ctx: OrganizationContext = Depends(resolve_organization_context),
) -> dict[str, Any]:
    identity_store = _identity_store(request)
    _require_project_creator(ctx)
    _require_local_runtime(request)
    try:
        execution = _project_lifecycle_service(request).execute(
            organization_id=ctx.organization_id,
            organization_public_id=ctx.organization_public_id,
            user_id=ctx.user_id,
            local_path=payload.local_path,
            name=payload.name,
            description=payload.description,
            goals=payload.goals,
            expected_operation=payload.expected_operation,
            expected_project_public_id=payload.expected_project_id,
            plan_token=payload.plan_token,
        )
    except Exception as exc:
        _raise_attachment_http_error(exc)
        raise AssertionError("unreachable")

    project = execution["project"]
    repository = execution["repository"]
    conversation = execution["conversation"]
    pdo = execution["pdo"]
    membership = identity_store.get_project_membership(
        organization_id=ctx.organization_id,
        project_id=project["id"],
        user_id=ctx.user_id,
    )
    project["membership_role"] = membership.get("role") if membership is not None else None
    project["local_path"] = repository["path"]
    project["chat_count"] = identity_store.count_chat_sessions_by_project(
        organization_id=ctx.organization_id,
    ).get(project["id"], 0)
    project["asset_count"] = _library_store(request).count_assets_by_project(
        organization_id=ctx.organization_id,
    ).get(project["id"], 0)
    result = _public_project(project)
    result["initial_room"] = {
        "session_hash": conversation["id"],
        "url": conversation["url"],
    }
    result["pdo"] = {
        "status": "ready",
        "initialized": True,
        "schema_version": REPOSITORY_SCHEMA_VERSION,
        "agent_count": pdo.agent_count,
        "error_code": None,
    }
    result["operation"] = execution["operation"]
    result["access_restored"] = execution["access_restored"]
    result["repository_continuity"] = execution["repository_continuity"]
    if execution["operation"] not in {"created", "adopted"}:
        response.status_code = status.HTTP_200_OK
    return result


@router.post(
    "/api/o/{organization_public_id}/projects/{project_public_id}/initialize",
    response_model=ProjectInitializationResponse,
    responses={204: {"description": "Project control plane is ready."}},
)
def initialize_project(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> Any:
    """Create or validate the existing project's PDO control plane without minting a project ID."""

    identity_store = _identity_store(request)
    _require_project_editor(request, ctx)
    _require_local_runtime(request)

    repository_store = _repository_store(request)
    project = identity_store.get_project(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
    )
    if project is None:
        raise HTTPException(status_code=404, detail="not found")
    log.info("project initialization started for %s", ctx.project_public_id)
    local_path = repository_store.list_project_repository_paths(
        ctx.organization_id
    ).get(str(ctx.project_id))
    if not local_path:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "pdo_repository_not_attached",
                "message": "Select a local folder for this project before opening it.",
            },
        )

    try:
        lifecycle = _project_lifecycle_service(request)
        plan = lifecycle.plan(
            organization_id=ctx.organization_id,
            organization_public_id=ctx.organization_public_id,
            user_id=ctx.user_id,
            local_path=local_path,
            expected_project_public_id=ctx.project_public_id,
        )
        execution = lifecycle.execute(
            organization_id=ctx.organization_id,
            organization_public_id=ctx.organization_public_id,
            user_id=ctx.user_id,
            local_path=local_path,
            name=project["name"],
            description=project["description"],
            goals=project["goals"],
            expected_operation=plan["operation"],
            expected_project_public_id=ctx.project_public_id,
            plan_token=plan["plan_token"],
        )
    except Exception as exc:
        _raise_attachment_http_error(exc)
        raise AssertionError("unreachable")

    project = execution["project"]
    repository = execution["repository"]
    conversation = execution["conversation"]
    project["membership_role"] = ctx.project_membership_role
    project["local_path"] = repository["path"]
    project["pdo"] = _pdo_summary(repository["path"])
    project["chat_count"] = identity_store.count_chat_sessions_by_project(
        organization_id=ctx.organization_id,
    ).get(ctx.project_id, 0)
    project["asset_count"] = _library_store(request).count_assets_by_project(
        organization_id=ctx.organization_id,
    ).get(ctx.project_id, 0)
    result = _public_project(project)
    result["initial_room"] = {
        "session_hash": conversation["id"],
        "url": conversation["url"],
    }
    result["operation"] = execution["operation"]
    result["access_restored"] = execution["access_restored"]
    result["repository_continuity"] = execution["repository_continuity"]
    log.info("project initialization completed for %s", ctx.project_public_id)
    if request.headers.get("prefer", "").strip().lower() == "return=minimal":
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return result


@router.patch("/api/o/{organization_public_id}/projects/{project_public_id}")
def update_project(
    payload: ProjectUpdateRequest,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> dict[str, Any]:
    require_project_write_role(request, ctx.project_membership_role)
    try:
        project = _identity_store(request).update_project(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            name=payload.name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if project is None:
        raise HTTPException(status_code=404, detail="not found")
    project["membership_role"] = ctx.project_membership_role
    project["chat_count"] = _identity_store(request).count_chat_sessions_by_project(
        organization_id=ctx.organization_id,
    ).get(project["id"], 0)
    project["asset_count"] = _library_store(request).count_assets_by_project(
        organization_id=ctx.organization_id,
    ).get(project["id"], 0)
    return _public_project(project)


@router.delete(
    "/api/o/{organization_public_id}/projects/{project_public_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_project(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> None:
    can_delete = (
        ctx.project_membership_role == "owner"
        or ctx.organization_membership_role in {"owner", "admin"}
    )
    if not can_delete:
        raise HTTPException(status_code=403, detail="project owner access required")
    identity = _identity_store(request)
    project = identity.get_project(
        organization_id=ctx.organization_id,
        project_id=ctx.project_id,
    )
    if project is None:
        raise HTTPException(status_code=404, detail="not found")
    chat_count = identity.count_chat_sessions_by_project(
        organization_id=ctx.organization_id,
    ).get(ctx.project_id, 0)
    asset_count = _library_store(request).count_assets_by_project(
        organization_id=ctx.organization_id,
    ).get(ctx.project_id, 0)
    if chat_count or asset_count:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "project_not_empty",
                "message": "A project with durable rooms or assets cannot be deleted.",
                "chat_count": chat_count,
                "asset_count": asset_count,
            },
        )
    try:
        deleted = identity.delete_project(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
        )
    except ProjectHasAgents as exc:
        raise HTTPException(status_code=409, detail={
            "code": "project_not_empty",
            "message": "A project with saved agents cannot be deleted.",
            "chat_count": chat_count, "asset_count": asset_count,
        }) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="not found")
