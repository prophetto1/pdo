"""Explicit endpoint contract registry (sim-style, contract-first).

Every safe HTTP route owns exactly one EndpointContract keyed by
``(method, path_template)``. Routes may no longer rely on path-prefix
heuristics for auth/scope/observability classification — the registry is
the source of truth and ``tests/test_endpoint_contract_registry.py``
enforces full coverage, no orphans, and canonical organization/project
identifier rules.

``canonical_status`` vocabulary:
- ``canonical``       — conforms to the target product canon (scoped, durable)
- ``legacy``          — live local-runtime surface awaiting canonical rescope
- ``internal``        — infra/agent-wrapper lane, not a product surface
- ``redirect_helper`` — convenience alias permitted by canon rule 7
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from fastapi import FastAPI

from app.endpoint_contract import (
    EndpointAuth,
    EndpointProxy,
    EndpointSurface,
    SAFE_METHODS,
    IGNORED_FASTAPI_ROUTES,
)

EndpointScope = Literal[
    "public",  # unauthenticated surface
    "user",  # authenticated user, no tenant context
    "organization",  # organization-scoped
    "project",  # organization + project scoped
    "organization_session",  # organization + chat-session scoped compatibility lane
    "organization_project_session",  # organization + project + chat-session scoped
    "runtime",  # agent/wrapper/process control lane
    "global",  # pre-tenancy single-room surface (legacy)
]
CanonicalStatus = Literal["canonical", "legacy", "internal", "redirect_helper"]


@dataclass(frozen=True)
class EndpointContract:
    method: str
    path: str
    auth: EndpointAuth
    proxy: EndpointProxy
    surface: EndpointSurface
    scope: EndpointScope
    canonical_status: CanonicalStatus
    data_owner: str
    tenant_param: str | None = None
    project_param: str | None = None
    session_param: str | None = None
    request_model: str = "untyped"
    response_model: str = "untyped"


_REGISTRY: dict[tuple[str, str], EndpointContract] = {}


def define_endpoint_contract(contract: EndpointContract) -> EndpointContract:
    key = (contract.method, contract.path)
    if key in _REGISTRY:
        raise ValueError(f"duplicate endpoint contract for {key}")
    _REGISTRY[key] = contract
    return contract


def contract_for(method: str, path: str) -> EndpointContract | None:
    return _REGISTRY.get((method.upper(), path))


def all_contracts() -> tuple[EndpointContract, ...]:
    return tuple(_REGISTRY.values())


def coverage_status(app: FastAPI) -> dict:
    from fastapi.routing import APIRoute

    live: set[tuple[str, str]] = set()
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods or set():
            if method in SAFE_METHODS and (method, route.path) not in IGNORED_FASTAPI_ROUTES:
                if not route.path.startswith(("/openapi", "/docs", "/redoc")):
                    live.add((method, route.path))
    contracted = {key for key in live if key in _REGISTRY}
    return {
        "total_routes": len(live),
        "contracted_routes": len(contracted),
        "uncontracted_routes": sorted(f"{m} {p}" for (m, p) in live - set(_REGISTRY)),
        "orphan_contracts": sorted(f"{m} {p}" for (m, p) in set(_REGISTRY) - live),
    }


def _c(
    method: str,
    path: str,
    auth: EndpointAuth,
    surface: EndpointSurface,
    scope: EndpointScope,
    status: CanonicalStatus,
    owner: str,
    *,
    proxy: EndpointProxy = "api",
    tenant: str | None = None,
    project: str | None = None,
    session: str | None = None,
    req: str = "untyped",
    res: str = "untyped",
) -> None:
    define_endpoint_contract(
        EndpointContract(
            method=method,
            path=path,
            auth=auth,
            proxy=proxy,
            surface=surface,
            scope=scope,
            canonical_status=status,
            data_owner=owner,
            tenant_param=tenant,
            project_param=project,
            session_param=session,
            request_model=req,
            response_model=res,
        )
    )


# --- identity (canonical: follows auth/user-scope canon) ---
_c("POST", "/auth/signup", "public", "identity", "user", "canonical", "identity_db.auth")
_c("POST", "/auth/login", "public", "identity", "user", "canonical", "identity_db.auth")
_c(
    "GET",
    "/auth/local-owner/setup-status",
    "public",
    "identity",
    "user",
    "internal",
    "identity_db.auth (loopback + local-mode guarded)",
    res="LocalOwnerSetupStatus",
)
_c(
    "POST",
    "/auth/local-owner/setup",
    "public",
    "identity",
    "user",
    "internal",
    "identity_db.auth (loopback + local-mode guarded)",
    req="LocalOwnerSetupRequest",
    res="AuthSession",
)
_c(
    "POST",
    "/auth/local-session",
    "public",
    "identity",
    "user",
    "internal",
    "identity_db.auth (loopback + local-mode guarded)",
    res="AuthSession",
)
_c("POST", "/auth/logout", "user-session", "identity", "user", "canonical", "identity_db.auth")
_c(
    "GET",
    "/auth/oauth/providers",
    "public",
    "identity",
    "user",
    "canonical",
    "runtime (oauth configuration discovery)",
    res="OAuthCapabilities",
)
_c(
    "GET",
    "/auth/oauth/{provider_name}",
    "public",
    "identity",
    "user",
    "canonical",
    "identity_db.auth",
)
_c(
    "GET",
    "/auth/oauth/{provider_name}/callback",
    "public",
    "identity",
    "user",
    "canonical",
    "identity_db.auth",
)
_c(
    "POST",
    "/auth/oauth/exchange",
    "public",
    "identity",
    "user",
    "canonical",
    "identity_db.auth",
    res="AuthSession",
)
_c("GET", "/api/user/account", "user-session", "identity", "user", "canonical", "identity_db.users")
_c("GET", "/api/user/account/security", "user-session", "identity", "user", "canonical", "identity_db.auth")
_c("PATCH", "/api/user/account", "user-session", "identity", "user", "canonical", "identity_db.auth")
_c("POST", "/api/user/account/password", "user-session", "identity", "user", "canonical", "identity_db.auth")
_c("POST", "/api/user/account/recovery-key", "user-session", "identity", "user", "canonical", "identity_db.auth")
_c("POST", "/auth/reset-password", "public", "identity", "user", "canonical", "identity_db.auth")
_c(
    "GET",
    "/api/user/organizations",
    "user-session",
    "identity",
    "user",
    "canonical",
    "identity_db.organizations",
)
_c(
    "POST",
    "/api/user/organizations",
    "user-session",
    "identity",
    "user",
    "canonical",
    "identity_db.organizations",
    req="CreateOrganizationRequest",
    res="CreateOrganizationResponse",
)
_c(
    "PATCH",
    "/api/user/active-organization",
    "user-session",
    "identity",
    "user",
    "canonical",
    "identity_db.organizations",
)
_c(
    "PATCH",
    "/api/user/active-context",
    "user-session",
    "identity",
    "organization_project_session",
    "canonical",
    "auth_sessions active organization/project/chat",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="ActiveContextRequest",
    res="UserAccount",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/invitations",
    "user-session",
    "identity",
    "organization",
    "canonical",
    "identity_db.organizations",
    tenant="organization_public_id",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/test-ids",
    "user-session",
    "identity",
    "organization",
    "canonical",
    "users + auth_credentials + organization_memberships",
    tenant="organization_public_id",
    res="TestIdList",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/test-ids",
    "user-session",
    "identity",
    "organization",
    "canonical",
    "users + auth_credentials + organization_memberships",
    tenant="organization_public_id",
    req="TestIdCreateRequest",
    res="TestId",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/test-ids/{test_id_public_id}",
    "user-session",
    "identity",
    "organization",
    "canonical",
    "users + auth_sessions + organization_memberships",
    tenant="organization_public_id",
    req="TestIdUpdateRequest",
    res="TestId",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/test-ids/{test_id_public_id}",
    "user-session",
    "identity",
    "organization",
    "canonical",
    "users + auth_credentials + auth_sessions + organization_memberships",
    tenant="organization_public_id",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects",
    "user-session",
    "projects",
    "organization",
    "canonical",
    "projects plus chat/library aggregate counts",
    tenant="organization_public_id",
    res="ProjectList",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/cloud",
    "user-session",
    "projects",
    "organization",
    "canonical",
    "projects + project memberships + R2 namespace",
    tenant="organization_public_id",
    req="ProjectCloudCreateRequest",
    res="CloudProjectResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/folder-plan",
    "platform-operator",
    "projects",
    "organization",
    "canonical",
    "read-only host folder + repository binding + repository-owned .pdo identity",
    tenant="organization_public_id",
    req="ProjectFolderPlanRequest",
    res="ProjectFolderPlanResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects",
    "platform-operator",
    "projects + project memberships + repository binding + repository-owned .pdo + chat_sessions",
    "organization",
    "canonical",
    "projects",
    tenant="organization_public_id",
    req="ProjectCreateRequest",
    res="ProjectInitializationResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/initialize",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "existing project repository binding + repository-owned .pdo + chat_sessions",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectInitializationResponse",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/projects/{project_public_id}",
    "user-session",
    "projects",
    "project",
    "canonical",
    "projects",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectUpdateRequest",
    res="Project",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/projects/{project_public_id}",
    "user-session",
    "projects",
    "project",
    "canonical",
    "projects; default project deletion is rejected",
    tenant="organization_public_id",
    project="project_public_id",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/library/assets",
    "user-session",
    "library",
    "project",
    "canonical",
    "organization_library_assets; mandatory project boundary",
    tenant="organization_public_id",
    project="project_public_id",
    res="LibraryAssetList",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/library/assets/{asset_id}/content",
    "user-session",
    "library",
    "project",
    "canonical",
    "project-bound organization_library_assets; read-only bounded content bytes",
    tenant="organization_public_id",
    project="project_public_id",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/library/uploads/config",
    "user-session",
    "library",
    "project",
    "canonical",
    "object_storage availability + MAX_LIBRARY_UPLOAD_BYTES",
    tenant="organization_public_id",
    project="project_public_id",
    res="LibraryUploadConfigResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/library/uploads",
    "user-session",
    "library",
    "project",
    "canonical",
    "project-bound organization_library_upload_reservations",
    tenant="organization_public_id",
    project="project_public_id",
    req="LibraryUploadReservationRequest",
    res="LibraryUploadReservation",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/library/uploads/{reservation_id}/complete",
    "user-session",
    "library",
    "project",
    "canonical",
    "project-bound organization_library_assets",
    tenant="organization_public_id",
    project="project_public_id",
    req="LibraryUploadCompletionRequest",
    res="LibraryAsset",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/projects/{project_public_id}/library/uploads/{reservation_id}",
    "user-session",
    "library",
    "project",
    "canonical",
    "project-bound organization_library_upload_reservations",
    tenant="organization_public_id",
    project="project_public_id",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/library/assets/{asset_id}/download-url",
    "user-session",
    "library",
    "project",
    "canonical",
    "project-bound organization_library_assets",
    tenant="organization_public_id",
    project="project_public_id",
    res="LibraryAssetDownload",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/documents/capability",
    "user-session",
    "documents",
    "project",
    "canonical",
    "short-lived project-scoped Papra Documents capability",
    tenant="organization_public_id",
    project="project_public_id",
    req="DocumentsCapabilityRequest",
    res="DocumentsCapability",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/knowledge-bases",
    "user-session",
    "knowledge-base",
    "organization",
    "canonical",
    "organization_knowledge_bases",
    tenant="organization_public_id",
    res="KnowledgeBaseList",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/knowledge-bases",
    "user-session",
    "knowledge-base",
    "organization",
    "canonical",
    "organization_knowledge_bases",
    tenant="organization_public_id",
    req="KnowledgeBaseCreateRequest",
    res="KnowledgeBase",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/knowledge-bases/{knowledge_base_id}",
    "user-session",
    "knowledge-base",
    "organization",
    "canonical",
    "organization_knowledge_base_documents",
    tenant="organization_public_id",
    res="KnowledgeBaseDetail",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/knowledge-bases/{knowledge_base_id}/documents",
    "user-session",
    "knowledge-base",
    "organization",
    "canonical",
    "organization_knowledge_base_documents",
    tenant="organization_public_id",
    req="KnowledgeBaseDocumentCreateRequest",
    res="KnowledgeBaseDocument",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/knowledge-bases",
    "user-session",
    "knowledge-base",
    "project",
    "canonical",
    "organization_knowledge_bases",
    tenant="organization_public_id",
    project="project_public_id",
    res="KnowledgeBaseList",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/knowledge-bases",
    "user-session",
    "knowledge-base",
    "project",
    "canonical",
    "organization_knowledge_bases",
    tenant="organization_public_id",
    project="project_public_id",
    req="KnowledgeBaseCreateRequest",
    res="KnowledgeBase",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/knowledge-bases/{knowledge_base_id}",
    "user-session",
    "knowledge-base",
    "project",
    "canonical",
    "organization_knowledge_base_documents",
    tenant="organization_public_id",
    project="project_public_id",
    res="KnowledgeBaseDetail",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/knowledge-bases/{knowledge_base_id}/documents",
    "user-session",
    "knowledge-base",
    "project",
    "canonical",
    "organization_knowledge_base_documents",
    tenant="organization_public_id",
    project="project_public_id",
    req="KnowledgeBaseDocumentCreateRequest",
    res="KnowledgeBaseDocument",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/knowledge-bases/{knowledge_base_id}/entries",
    "user-session",
    "knowledge-base",
    "project",
    "canonical",
    "organization_knowledge_base_entries",
    tenant="organization_public_id",
    project="project_public_id",
    res="KnowledgeEntryList",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/knowledge-bases/{knowledge_base_id}/entries",
    "user-session",
    "knowledge-base",
    "project",
    "canonical",
    "organization_knowledge_base_entries",
    tenant="organization_public_id",
    project="project_public_id",
    req="KnowledgeEntryCreateRequest",
    res="KnowledgeEntry",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/knowledge-bases/{knowledge_base_id}/entries/{entry_id}",
    "user-session",
    "knowledge-base",
    "project",
    "canonical",
    "organization_knowledge_base_entries",
    tenant="organization_public_id",
    project="project_public_id",
    res="KnowledgeEntry",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/projects/{project_public_id}/knowledge-bases/{knowledge_base_id}/entries/{entry_id}",
    "user-session",
    "knowledge-base",
    "project",
    "canonical",
    "organization_knowledge_base_entries",
    tenant="organization_public_id",
    project="project_public_id",
    req="KnowledgeEntryUpdateRequest",
    res="KnowledgeEntry",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/projects/{project_public_id}/knowledge-bases/{knowledge_base_id}/entries/{entry_id}",
    "user-session",
    "knowledge-base",
    "project",
    "canonical",
    "organization_knowledge_base_entries",
    tenant="organization_public_id",
    project="project_public_id",
    res="KnowledgeEntryDeleted",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/skills",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_skills",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectSkillList",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/skills",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_skills",
    tenant="organization_public_id",
    project="project_public_id",
    req="SkillCreateRequest",
    res="ProjectSkill",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/skills/{skill_id}",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_skill_versions",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectSkillDetail",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/projects/{project_public_id}/skills/{skill_id}",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_skills",
    tenant="organization_public_id",
    project="project_public_id",
    req="SkillUpdateRequest",
    res="ProjectSkill",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/projects/{project_public_id}/skills/{skill_id}",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_skills",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectSkillArchived",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/skills/{skill_id}/versions",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_skill_versions",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectSkillVersionList",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/skills/{skill_id}/versions",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_skill_versions",
    tenant="organization_public_id",
    project="project_public_id",
    req="SkillVersionCreateRequest",
    res="ProjectSkillVersion",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/skills/{skill_id}/install",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_skill_installations",
    tenant="organization_public_id",
    project="project_public_id",
    req="SkillInstallRequest",
    res="ProjectSkillInstallation",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/projects/{project_public_id}/skills/{skill_id}/install/{agent_public_id}",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_skill_installations",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectSkillUninstalled",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/issues",
    "user-session",
    "board",
    "project",
    "canonical",
    "project_issues",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectIssueList",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/issues",
    "user-session",
    "board",
    "project",
    "canonical",
    "project_issues",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectIssueCreateRequest",
    res="ProjectIssue",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/issues/boards",
    "user-session",
    "board",
    "project",
    "canonical",
    "project_issue_boards",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectIssueBoardList",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/issues/boards",
    "user-session",
    "board",
    "project",
    "canonical",
    "project_issue_boards",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectIssueBoardCreateRequest",
    res="ProjectIssueBoard",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/projects/{project_public_id}/issues/boards/{board_id}",
    "user-session",
    "board",
    "project",
    "canonical",
    "project_issue_boards",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectIssueBoardUpdateRequest",
    res="ProjectIssueBoard",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/projects/{project_public_id}/issues/boards/{board_id}",
    "user-session",
    "board",
    "project",
    "canonical",
    "project_issue_boards",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectIssueBoardDeleted",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/issues/{issue_id}",
    "user-session",
    "board",
    "project",
    "canonical",
    "project_issues",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectIssueDetail",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/projects/{project_public_id}/issues/{issue_id}",
    "user-session",
    "board",
    "project",
    "canonical",
    "project_issues",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectIssueUpdateRequest",
    res="ProjectIssue",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/issues/{issue_id}/comments",
    "user-session",
    "board",
    "project",
    "canonical",
    "project_issue_comments",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectIssueCommentCreateRequest",
    res="ProjectIssueComment",
)

_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/routines",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_routines + project_routine_runs + chat_sessions + repository_attachments",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectRoutineList",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/routines",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_routines + project_routine_runs + chat_sessions + repository_attachments",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectRoutineCreateRequest",
    res="ProjectRoutine",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/routines/{routine_id}",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_routines + project_routine_runs + chat_sessions + repository_attachments",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectRoutineDetail",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/projects/{project_public_id}/routines/{routine_id}",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_routines + project_routine_runs + chat_sessions + repository_attachments",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectRoutineUpdateRequest",
    res="ProjectRoutine",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/projects/{project_public_id}/routines/{routine_id}",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_routines + project_routine_runs",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectRoutineDeleted",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/routines/{routine_id}/run",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_routines + project_routine_runs + agent_runtime_queue_items",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectRoutineRun",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/routines/{routine_id}/runs",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_routine_runs + chat_sessions",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectRoutineRunList",
)

# --- system / contract / observability / runtime topology (internal infra) ---
_c(
    "GET",
    "/healthz",
    "public",
    "system-health",
    "public",
    "internal",
    "runtime",
    proxy="direct-backend",
)
_c(
    "GET",
    "/schemas/pydantic/status",
    "public",
    "contract-status",
    "public",
    "internal",
    "contract code",
    proxy="direct-backend",
)
_c(
    "GET",
    "/schemas/endpoint-contracts/status",
    "public",
    "contract-status",
    "public",
    "internal",
    "endpoint registry",
    proxy="direct-backend",
    res="coverage_status dict",
)
_c(
    "GET",
    "/observability/endpoints",
    "platform-operator",
    "observability",
    "public",
    "internal",
    "endpoint registry",
    proxy="observability",
)
_c(
    "GET",
    "/observability/status",
    "platform-operator",
    "observability",
    "public",
    "internal",
    "otel/jsonl exporters",
    proxy="observability",
)
_c(
    "GET",
    "/observability/traces",
    "platform-operator",
    "observability",
    "public",
    "internal",
    "otel jsonl trace reader",
    proxy="observability",
    res="ObservabilityTraceEnvelope",
)
_c(
    "GET",
    "/observability/metrics",
    "platform-operator",
    "observability",
    "public",
    "internal",
    "otel jsonl metric reader",
    proxy="observability",
    res="ObservabilityMetricEnvelope",
)
_c(
    "GET",
    "/observability/health",
    "platform-operator",
    "observability",
    "public",
    "internal",
    "otel and jaeger reachability probe",
    proxy="observability",
    res="ObservabilityHealth",
)
_c(
    "GET",
    "/api/runtime/ports",
    "public",
    "runtime-topology",
    "public",
    "internal",
    "runtime contract",
)
_c(
    "GET",
    "/uploads/{filename}",
    "public",
    "upload-assets",
    "global",
    "legacy",
    "R2 object storage",
    proxy="uploads",
)

# --- agent wrapper lanes (internal runtime control) ---
_c(
    "POST",
    "/api/register",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "internal",
    "runtime registry",
)
_c(
    "POST",
    "/api/deregister/{name}",
    "local-or-agent-bearer",
    "agent-runtime",
    "runtime",
    "internal",
    "runtime registry",
)
_c(
    "POST",
    "/api/heartbeat/{agent_name}",
    "local-or-agent-bearer",
    "agent-runtime",
    "runtime",
    "internal",
    "runtime registry",
)
_c(
    "POST",
    "/api/label/{name}",
    "user-session",
    "agent-runtime",
    "runtime",
    "internal",
    "runtime registry",
)
_c(
    "DELETE",
    "/api/hat/{agent_name}",
    "user-session",
    "agent-runtime",
    "runtime",
    "internal",
    "runtime registry",
)
_c(
    "POST",
    "/api/trigger-agent",
    "user-session",
    "agent-runtime",
    "runtime",
    "internal",
    "agent queue JSONL",
)
_c(
    "GET",
    "/api/status",
    "user-session",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "project-scoped runtime registry",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "GET",
    "/api/roles",
    "user-session-or-local-agent-bearer",
    "agent-runtime",
    "runtime",
    "internal",
    "roles store",
)
_c(
    "POST",
    "/api/roles/{agent_name}",
    "user-session-or-local-agent-bearer",
    "agent-runtime",
    "runtime",
    "internal",
    "roles store",
)
_c("GET", "/api/mcp/tools", "user-session", "mcp", "runtime", "internal", "mcp bridge")

# --- terminal / approval relay (legacy local-runtime product surface) ---
_c(
    "POST",
    "/api/terminal/{agent_name}",
    "user-session-or-agent-bearer",
    "terminal",
    "runtime",
    "legacy",
    "in-memory snapshots + room lane",
)
_c(
    "GET",
    "/api/terminal/{agent_name}",
    "platform-operator",
    "terminal",
    "runtime",
    "legacy",
    "in-memory snapshots",
)
_c(
    "POST",
    "/api/terminal/{agent_name}/input",
    "platform-operator",
    "terminal",
    "runtime",
    "legacy",
    "input JSONL lane",
)
_c(
    "GET",
    "/api/terminal-runtimes",
    "platform-operator",
    "agent-runtime",
    "runtime",
    "legacy",
    "in-memory snapshots + registry",
)
_c(
    "GET",
    "/api/terminals",
    "platform-operator",
    "agent-runtime",
    "runtime",
    "legacy",
    "terminal session manager",
)

# Hosted configuration is separate from local execution and from account grants.
_c(
    "GET", "/api/o/{organization_public_id}/harness-catalog",
    "user-session", "settings", "organization", "canonical", "organization_harness_offers",
    tenant="organization_public_id", res="HarnessCatalog",
)
_c(
    "PUT", "/api/o/{organization_public_id}/harness-catalog/{harness_id}/{provider_key}",
    "user-session", "settings", "organization", "canonical", "organization_harness_offers",
    tenant="organization_public_id", req="CatalogChange", res="CatalogItem",
)
_c(
    "PUT", "/api/o/{organization_public_id}/harness-catalog/{harness_id}/{provider_key}/setup",
    "user-session", "settings", "organization", "canonical", "organization_harness_offers",
    tenant="organization_public_id", req="RuntimeSetupSave", res="CatalogItem",
)
_c(
    "GET", "/api/o/{organization_public_id}/projects/{project_public_id}/harness-catalog",
    "user-session", "settings", "project", "canonical", "project_harness_selections",
    tenant="organization_public_id", project="project_public_id", res="HarnessCatalog",
)
_c(
    "PUT", "/api/o/{organization_public_id}/projects/{project_public_id}/harness-catalog/{harness_id}/{provider_key}",
    "user-session", "settings", "project", "canonical", "project_harness_selections",
    tenant="organization_public_id", project="project_public_id", req="ProjectCatalogChange", res="CatalogItem",
)
_c(
    "PUT", "/api/o/{organization_public_id}/projects/{project_public_id}/harness-catalog/{harness_id}/{provider_key}/setup",
    "user-session", "settings", "project", "canonical", "project_harness_selections",
    tenant="organization_public_id", project="project_public_id", req="ProjectRuntimeSetupSave", res="CatalogItem",
)

# --- project-bound agent definitions, memory, and invocation ---
_c(
    "GET", "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/builds",
    "user-session", "agent-runtime", "project", "canonical", "agent_definition_revisions",
    tenant="organization_public_id", project="project_public_id", res="AgentBuildList",
)
_c(
    "POST", "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/builds",
    "user-session", "agent-runtime", "project", "canonical", "agent_definition_revisions",
    tenant="organization_public_id", project="project_public_id", req="CreateAgentBuild", res="AgentBuildReceipt",
)
_c(
    "GET", "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/{agent_public_id}/build",
    "user-session", "agent-runtime", "project", "canonical", "agent_definition_revisions",
    tenant="organization_public_id", project="project_public_id", res="AgentBuild",
)
_c(
    "PUT", "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/{agent_public_id}/build",
    "user-session", "agent-runtime", "project", "canonical", "agent_definition_revisions",
    tenant="organization_public_id", project="project_public_id", req="EditAgentBuild", res="AgentBuildReceipt",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/{agent_public_id}/profile",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_definitions",
    tenant="organization_public_id",
    project="project_public_id",
    res="AgentProfileResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_definitions",
    tenant="organization_public_id",
    project="project_public_id",
    res="AgentDefinitionListResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/capabilities",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_capabilities",
    tenant="organization_public_id",
    project="project_public_id",
    res="AgentCapabilityCatalogResponse",
)
# This exact route retains the handler's user-session/project context and loopback guard.
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/execution-options",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_execution_options",
    tenant="organization_public_id",
    project="project_public_id",
    res="ExecutionOptionsResponseV2",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/setup-presets",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_setup_presets",
    tenant="organization_public_id",
    project="project_public_id",
    req="none",
    res="SetupPresetsResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/setup-presets/codex/account",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_setup_presets",
    tenant="organization_public_id",
    project="project_public_id",
    req="none",
    res="CodexAccountView",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/setup-presets/codex/sign-in",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_setup_presets",
    tenant="organization_public_id",
    project="project_public_id",
    req="CodexSignInRequest",
    res="CodexAccountView",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/setup-presets/codex/sign-in/{attempt_id}",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_setup_presets",
    tenant="organization_public_id",
    project="project_public_id",
    req="none",
    res="CodexAccountView",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_definitions",
    tenant="organization_public_id",
    project="project_public_id",
    req="AgentDefinitionCreateRequest",
    res="AgentDefinitionResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/{public_id}/publish",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_definitions",
    tenant="organization_public_id",
    project="project_public_id",
    res="AgentDefinitionResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/runtime-binding-candidates",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_runtime_bindings",
    tenant="organization_public_id",
    project="project_public_id",
    res="AgentRuntimeBindingCandidateListResponse",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/{agent_public_id}/runtime-binding",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_definitions",
    tenant="organization_public_id",
    project="project_public_id",
    req="AgentRuntimeBindingUpdateRequest",
    res="AgentRuntimeBindingUpdateResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions/runtime-bindings",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "agent_runtime_bindings",
    tenant="organization_public_id",
    project="project_public_id",
    res="RuntimeBindingResponse[]",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/customizations",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "project_customizations",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectCustomizationIndexResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/customizations/{section}",
    "user-session",
    "agent-runtime",
    "project",
    "canonical",
    "project_customizations",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectCustomizationSectionResponse",
)

# --- launchers / runtime config (legacy local-runtime control surface) ---
_c(
    "GET",
    "/api/launchers/profiles",
    "user-session",
    "launcher",
    "runtime",
    "legacy",
    "launcher profiles",
    res="LauncherProfilesResponse",
)
_c(
    "POST",
    "/api/launchers/dry-run",
    "user-session",
    "launcher",
    "runtime",
    "legacy",
    "launcher profiles",
    res="LauncherDryRunResponse",
)
_c(
    "POST",
    "/api/launchers/start",
    "user-session",
    "launcher",
    "runtime",
    "legacy",
    "launcher processes",
)
_c(
    "POST",
    "/api/launchers/stop",
    "user-session",
    "launcher",
    "runtime",
    "legacy",
    "launcher processes",
)
_c(
    "GET",
    "/api/launchers/status",
    "user-session",
    "launcher",
    "runtime",
    "legacy",
    "launcher processes",
)
_c(
    "GET",
    "/api/agents/runtime-config",
    "user-session",
    "agent-runtime",
    "runtime",
    "legacy",
    "config.local.toml",
    res="AgentRuntimeConfigList",
)
_c(
    "PUT",
    "/api/agents/{agent}/runtime-config",
    "user-session",
    "agent-runtime",
    "runtime",
    "legacy",
    "config.local.toml",
    req="TransportUpdateRequest",
    res="AgentRuntimeConfig",
)

# --- room lane: messages / proposals (scoped Postgres) ---
_c(
    "GET",
    "/api/messages",
    "user-session-or-agent-bearer",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "chat_messages",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/send",
    "user-session-or-agent-bearer",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "chat_messages; agent bearer + scope query",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/messages/{msg_id}/demote",
    "user-session",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "chat_messages",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/messages/{msg_id}/resolve_decision",
    "user-session",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "chat_messages",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/messages/{msg_id}/resolve_rule_proposal",
    "user-session",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "chat_messages",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/messages/{msg_id}/demote_rule_proposal",
    "user-session",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "chat_messages",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)

# --- board stores (legacy, pre-tenancy) ---
_c(
    "GET",
    "/api/jobs",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "jobs store; status todo/active/closed + archived flag",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/jobs",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "jobs store; status todo/active/closed + archived flag",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/jobs/reorder",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "jobs store; reorder canonical status lanes",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "DELETE",
    "/api/jobs/{job_id}",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "jobs store; non-permanent sets closed + archived",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "PATCH",
    "/api/jobs/{job_id}",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "jobs store; status/archived/version round-trip; stale version returns 409",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "GET",
    "/api/jobs/{job_id}/messages",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "jobs store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/jobs/{job_id}/messages",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "jobs store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "DELETE",
    "/api/jobs/{job_id}/messages/{msg_id}",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "jobs store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/jobs/{job_id}/messages/{msg_index}/resolve",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "jobs store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "GET",
    "/api/locked",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "locked store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/locked",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "locked store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "DELETE",
    "/api/locked/{locked_id}",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "locked store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "PATCH",
    "/api/locked/{locked_id}",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "locked store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "GET",
    "/api/pins",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "chat_message_pins",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/pins",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "chat_message_pins",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "DELETE",
    "/api/pins",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "chat_message_pins",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "DELETE",
    "/api/pins/{message_id}",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "chat_message_pins",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "PATCH",
    "/api/pins/{message_id}",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "chat_message_pins",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "GET",
    "/api/rules",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "rules store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/rules",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "rules store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "GET",
    "/api/rules/active",
    "user-session-or-agent-bearer",
    "board",
    "organization_project_session",
    "canonical",
    "rules store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/rules/agent_sync/{agent_name}",
    "user-session-or-agent-bearer",
    "board",
    "organization_project_session",
    "canonical",
    "rules store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "GET",
    "/api/rules/freshness",
    "user-session-or-agent-bearer",
    "board",
    "organization_project_session",
    "canonical",
    "rules store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/rules/remind",
    "user-session-or-agent-bearer",
    "board",
    "organization_project_session",
    "canonical",
    "rules store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "DELETE",
    "/api/rules/{rule_id}",
    "user-session-or-agent-bearer",
    "board",
    "organization_project_session",
    "canonical",
    "rules store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "PATCH",
    "/api/rules/{rule_id}",
    "user-session-or-agent-bearer",
    "board",
    "organization_project_session",
    "canonical",
    "rules store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c("GET", "/api/schedules", "user-session", "board", "global", "legacy", "schedules store")
_c("POST", "/api/schedules", "user-session", "board", "global", "legacy", "schedules store")
_c(
    "DELETE",
    "/api/schedules/{schedule_id}",
    "user-session",
    "board",
    "global",
    "legacy",
    "schedules store",
)
_c(
    "PATCH",
    "/api/schedules/{schedule_id}/toggle",
    "user-session",
    "board",
    "global",
    "legacy",
    "schedules store",
)
_c("GET", "/api/sessions/active", "user-session", "board", "global", "legacy", "sessions store")
_c("GET", "/api/sessions/active-all", "user-session", "board", "global", "legacy", "sessions store")
_c(
    "POST",
    "/api/sessions/request-draft",
    "user-session",
    "board",
    "global",
    "legacy",
    "sessions store",
)
_c(
    "POST",
    "/api/sessions/save-draft",
    "user-session",
    "board",
    "global",
    "legacy",
    "sessions store",
)
_c(
    "POST",
    "/api/sessions/start",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "project/session-scoped sessions store",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "GET",
    "/api/sessions/templates",
    "user-session",
    "board",
    "organization_project_session",
    "canonical",
    "organization-scoped templates resolved through project/session membership",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "DELETE",
    "/api/sessions/templates/{template_id}",
    "user-session",
    "board",
    "global",
    "legacy",
    "sessions store",
)
_c(
    "POST",
    "/api/sessions/{session_id}/end",
    "user-session",
    "board",
    "global",
    "legacy",
    "sessions store",
)
_c(
    "GET",
    "/api/right-rail/capabilities",
    "user-session",
    "board",
    "global",
    "legacy",
    "board capability flags",
)

# --- machine-local environment ---
_c(
    "GET",
    "/api/local-runtime/local-environment/response-capture",
    "platform-operator",
    "platform",
    "global",
    "canonical",
    "PDO_HOME local-environment config + local capture bucket",
    res="ResponseCaptureStatus",
)
_c(
    "PUT",
    "/api/local-runtime/local-environment/response-capture",
    "platform-operator",
    "platform",
    "global",
    "canonical",
    "PDO_HOME local-environment config + local capture bucket",
    req="ResponseCaptureUpdate",
    res="ResponseCaptureStatus",
)
_c(
    "POST",
    "/api/local-runtime/local-environment/response-capture/run",
    "platform-operator",
    "platform",
    "global",
    "canonical",
    "Codex local sessions + PDO_HOME local-environment config + local capture bucket",
    req="none",
    res="ResponseCaptureRunResult",
)

# --- home start (legacy, pre-tenancy) ---
_c(
    "GET",
    "/api/local-runtime/local-repositories",
    "platform-operator",
    "platform",
    "global",
    "legacy",
    "platform_repositories + loopback host working folder",
    res="LocalRepositoryPage",
)
_c(
    "POST",
    "/api/local-runtime/local-repositories",
    "platform-operator",
    "platform",
    "global",
    "legacy",
    "platform_repositories + loopback host working folder",
    req="LocalRepositoryRegisterRequest",
    res="LocalRepositorySummary",
)
_c(
    "POST",
    "/api/local-runtime/local-repositories/pick-folder",
    "platform-operator",
    "platform",
    "global",
    "legacy",
    "host OS folder dialog",
    res="LocalFolderPickResponse",
)
_c(
    "POST",
    "/api/local-runtime/local-repositories/{repository_id}/conversations",
    "platform-operator",
    "home-start",
    "global",
    "legacy",
    "platform_repositories + repository_attachments + chat_sessions",
    res="ConversationCreateResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/local-repositories/{repository_id}/conversations",
    "platform-operator",
    "home-start",
    "project",
    "canonical",
    "platform_repositories + repository_attachments + chat_sessions",
    tenant="organization_public_id",
    project="project_public_id",
    res="ConversationCreateResponse",
)
_c(
    "GET",
    "/api/local-runtime/room-invocation-options",
    "platform-operator",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "repository attachment + platform-owned adapter + repository-owned .pdo data + agent_runtime_sessions",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/local-runtime/room-invocations",
    "platform-operator",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "repository attachment + platform-owned adapter + repository-owned .pdo data + governed wrapper + agent_runtime_sessions",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="RoomInvocationRequest",
)
_c(
    "POST",
    "/api/local-runtime/room-invocations/{runtime_session_id}/stop",
    "platform-operator",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "room-owned governed wrapper + agent_runtime_sessions",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="RoomInvocationStopRequest",
)
_c(
    "POST",
    "/api/conversations",
    "user-session",
    "home-start",
    "global",
    "legacy",
    "chat_sessions project assignment + home_start metadata",
)
_c(
    "GET",
    "/api/conversations/recent",
    "user-session",
    "home-start",
    "global",
    "legacy",
    "identity-scoped chat_sessions project assignment + home_start metadata",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/recent",
    "user-session",
    "home-start",
    "project",
    "canonical",
    "project-bound chat_sessions + home_start metadata",
    tenant="organization_public_id",
    project="project_public_id",
    res="ConversationPage",
)
_c(
    "GET",
    "/api/conversations/{session_hash}",
    "user-session",
    "home-start",
    "global",
    "legacy",
    "chat_sessions project assignment + home_start metadata",
)
_c(
    "PATCH",
    "/api/conversations/{session_hash}",
    "user-session",
    "home-start",
    "global",
    "legacy",
    "chat_sessions title/archive/project assignment + home_start metadata",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}",
    "user-session",
    "home-start",
    "organization_project_session",
    "canonical",
    "project-bound chat_sessions + home_start metadata",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="ConversationSummary",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}",
    "user-session",
    "home-start",
    "organization_project_session",
    "canonical",
    "project-bound chat_sessions title/archive/project assignment + home_start metadata",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="ConversationUpdateRequest",
    res="ConversationSummary",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/chats",
    "user-session",
    "session-chats",
    "organization_project_session",
    "canonical",
    "project_sessions + project_session_chats + child chat_sessions",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="SessionChatListResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/chats",
    "user-session",
    "session-chats",
    "organization_project_session",
    "canonical",
    "project_sessions + project_session_chats + child chat_sessions",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="SessionChatCreateRequest",
    res="SessionChatResponse",
)
_c(
    "PUT",
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/chats/order",
    "user-session",
    "session-chats",
    "organization_project_session",
    "canonical",
    "atomic project_session_chats position reorder",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="SessionChatOrderRequest",
    res="SessionChatListResponse",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/chats/{chat_hash}",
    "user-session",
    "session-chats",
    "organization_project_session",
    "canonical",
    "project_session_chats visibility + child chat_sessions title",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="SessionChatUpdateRequest",
    res="SessionChatResponse",
)
_THREAD_TABS = "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/chats/{chat_hash}/browser-tabs"
for _method, _suffix, _auth, _req, _res in (
    ("GET", "", "user-session", "none", "BrowserListResponse"),
    ("GET", "/{tab_id}/frame", "user-session", "none", "BrowserFrameResponse"),
    ("POST", "/{tab_id}/control", "platform-operator", "ControlRequest", "BrowserTabResponse"),
    ("POST", "/{tab_id}/click", "platform-operator", "PointerRequest", "none"),
):
    _c(_method, _THREAD_TABS + _suffix, _auth, "session-chats", "organization_project_session", "canonical",
       "local runtime tab bound to the open project conversation",
       tenant="organization_public_id", project="project_public_id", session="session_hash", req=_req, res=_res)

_c("GET", "/api/git/branches/search", "user-session", "home-start", "global", "legacy", "host git")
_c(
    "GET",
    "/api/git/repositories/search",
    "user-session",
    "home-start",
    "global",
    "legacy",
    "host git",
)
_c("GET", "/api/repositories", "user-session", "home-start", "global", "legacy", "host git")
_c("GET", "/api/repositories/search", "user-session", "home-start", "global", "legacy", "host git")
_c(
    "GET",
    "/api/repositories/{repository:path}/branches",
    "user-session",
    "home-start",
    "global",
    "legacy",
    "host git",
)
_c(
    "GET",
    "/api/suggested-tasks",
    "user-session",
    "home-start",
    "global",
    "legacy",
    "home_start store",
)

# --- project conversation workspace (canonical, exact attached repository) ---
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/dock-locations/image",
    "user-session",
    "image-dock",
    "project",
    "canonical",
    "project_dock_locations + attached project repository",
    tenant="organization_public_id",
    project="project_public_id",
    res="ImageLocationResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/dock-locations/image/pick",
    "platform-operator",
    "image-dock",
    "project",
    "canonical",
    "native host folder picker + project_dock_locations",
    tenant="organization_public_id",
    project="project_public_id",
    res="ImageFolderPickResponse",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/projects/{project_public_id}/dock-locations/image",
    "platform-operator",
    "image-dock",
    "project",
    "canonical",
    "project_dock_locations reset to attached project repository",
    tenant="organization_public_id",
    project="project_public_id",
    res="ImageLocationResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/image/items",
    "user-session",
    "image-dock",
    "organization_project_session",
    "canonical",
    "project_dock_locations + exact attached host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="ImageInventoryResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/image/items/{image_id}/content",
    "user-session",
    "image-dock",
    "organization_project_session",
    "canonical",
    "validated Image inventory + exact attached host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="FileResponse",
)

_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/capabilities",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + native host mutation capability",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="WorkspaceCapabilitiesResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/changes",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + host git worktree",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="WorkspaceChanges",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/diff",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + host git worktree",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="WorkspaceDiff",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/file",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="WorkspaceFileResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/recovery/{recovery_id}",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + protected host recovery journal",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="WorkspaceMutationResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/tree",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="WorkspaceTreeResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/tree",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectWorkspaceTreeResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/changes",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + host git worktree",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectWorkspaceChangesResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/file",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectWorkspaceFileResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/diff",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + host git worktree",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectWorkspaceDiffResponse",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/capabilities",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + native host mutation probe",
    tenant="organization_public_id",
    project="project_public_id",
    res="ProjectWorkspaceCapabilitiesResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/file",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + native host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectWorkspaceCreateRequest",
    res="ProjectWorkspaceMutationResponse",
)
_c(
    "PUT",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/file",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + native host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectWorkspaceSaveRequest",
    res="ProjectWorkspaceMutationResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/directory",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + native host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectWorkspaceCreateRequest",
    res="ProjectWorkspaceMutationResponse",
)
_c(
    "PATCH",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/entry",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + native host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectWorkspaceRenameRequest",
    res="ProjectWorkspaceMutationResponse",
)
_c(
    "DELETE",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/entry",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + native host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectWorkspaceDeleteRequest",
    res="ProjectWorkspaceMutationResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/workspace/import",
    "platform-operator",
    "projects",
    "project",
    "canonical",
    "durable project repository custody + protected host import transaction",
    tenant="organization_public_id",
    project="project_public_id",
    req="application/octet-stream",
    res="ProjectWorkspaceMutationResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/directory",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + native host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="WorkspaceCreateRequest",
    res="WorkspaceMutationResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/file",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + native host filesystem",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="WorkspaceCreateRequest",
    res="WorkspaceMutationResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/import",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + protected host import transaction",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="application/octet-stream",
    res="WorkspaceMutationResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/recovery/{recovery_id}/cleanup",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + protected host recovery journal",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="WorkspaceCleanupRequest",
    res="WorkspaceMutationResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/recovery/{recovery_id}/keep-current",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + protected host recovery journal",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="WorkspaceKeepCurrentRequest",
    res="WorkspaceMutationResponse",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/recovery/{recovery_id}/restore",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + protected host recovery journal",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="none",
    res="WorkspaceMutationResponse",
)
_c(
    "PUT",
    "/api/o/{organization_public_id}/projects/{project_public_id}/conversations/{session_hash}/workspace/file",
    "platform-operator",
    "projects",
    "organization_project_session",
    "canonical",
    "exact repository attachment + protected host save transaction",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="WorkspaceSaveRequest",
    res="WorkspaceMutationResponse",
)

# --- workspace files (legacy, pre-tenancy; host filesystem) ---
_c(
    "GET",
    "/api/workspace/changes",
    "platform-operator",
    "agent-runtime",
    "global",
    "legacy",
    "host git worktree",
)
_c(
    "GET",
    "/api/workspace/diff",
    "platform-operator",
    "agent-runtime",
    "global",
    "legacy",
    "host git worktree",
)
_c(
    "GET",
    "/api/workspace/diff-document",
    "platform-operator",
    "agent-runtime",
    "global",
    "legacy",
    "host git worktree",
)
_c(
    "GET",
    "/api/workspace/file",
    "platform-operator",
    "agent-runtime",
    "global",
    "legacy",
    "host filesystem",
)
_c(
    "PUT",
    "/api/workspace/file",
    "platform-operator",
    "agent-runtime",
    "global",
    "legacy",
    "host filesystem",
)
_c(
    "GET",
    "/api/workspace/tree",
    "platform-operator",
    "agent-runtime",
    "global",
    "legacy",
    "host filesystem",
)

# --- model providers (K-layer registry, MDA Deployment record; tenancy
# ruling pending — global+legacy until Jon decides platform-global vs
# workspace-scoped; untyped models = visible debt, Pydantic pass queued) ---
_c(
    "GET",
    "/api/model-providers",
    "user-session",
    "board",
    "global",
    "legacy",
    "model_providers store (JSON/db)",
)
_c(
    "POST",
    "/api/model-providers",
    "platform-operator",
    "board",
    "global",
    "legacy",
    "model_providers store (JSON/db)",
)
_c(
    "GET",
    "/api/model-providers/{provider_id}",
    "user-session",
    "board",
    "global",
    "legacy",
    "model_providers store (JSON/db)",
)
_c(
    "PATCH",
    "/api/model-providers/{provider_id}",
    "platform-operator",
    "board",
    "global",
    "legacy",
    "model_providers store (JSON/db)",
)
_c(
    "DELETE",
    "/api/model-providers/{provider_id}",
    "platform-operator",
    "board",
    "global",
    "legacy",
    "model_providers store (JSON/db)",
)

# --- canonical organization provider/model/Service Role authority ---
_c(
    "GET",
    "/api/organizations/{organization_public_id}/provider-catalog/providers",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "immutable provider catalog + sanitized organization availability",
    tenant="organization_public_id",
    res="CatalogPage<ProviderSummary>",
)
_c(
    "GET",
    "/api/organizations/{organization_public_id}/provider-catalog/targets",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "immutable provider catalog + target policy + readiness projections",
    tenant="organization_public_id",
    res="CatalogPage<CatalogTargetSummary>",
)
_c(
    "GET",
    "/api/organizations/{organization_public_id}/provider-catalog/llm-models",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "immutable LLM catalog",
    tenant="organization_public_id",
    res="CatalogPage<LlmModelSummary>",
)
_c(
    "GET",
    "/api/organizations/{organization_public_id}/provider-catalog/llm-model",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "immutable LLM catalog",
    tenant="organization_public_id",
    res="LlmModelDetail",
)
_c(
    "GET",
    "/api/organizations/{organization_public_id}/provider-connections",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "model_providers + provider_connection_capabilities + safe verification projection",
    tenant="organization_public_id",
    res="ProviderConnectionPage",
)
_c(
    "POST",
    "/api/organizations/{organization_public_id}/provider-connections",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "model_providers + provider_connection_capabilities",
    tenant="organization_public_id",
    req="ProviderConnectionCreate",
    res="ProviderConnectionDetail",
)
_c(
    "GET",
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "model_providers + provider_connection_capabilities + safe verification projection",
    tenant="organization_public_id",
    res="ProviderConnectionDetail",
)
_c(
    "PATCH",
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "model_providers + provider_connection_capabilities",
    tenant="organization_public_id",
    req="ProviderConnectionPatch",
    res="ProviderConnectionDetail",
)
_c(
    "PUT",
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}/credential",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "provider_connection_secrets encrypted envelope",
    tenant="organization_public_id",
    req="ProviderCredentialReplace",
    res="ProviderConnectionDetail",
)
_c(
    "DELETE",
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}/credential",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "provider_connection_secrets encrypted envelope",
    tenant="organization_public_id",
)
_c(
    "DELETE",
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "model_providers with reference-protected hard delete",
    tenant="organization_public_id",
)
_c(
    "POST",
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}/actions",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "provider_connection_actions + append-only action events",
    tenant="organization_public_id",
    req="ProviderConnectionActionCreate",
    res="ProviderConnectionActionAccepted",
)
_c(
    "POST",
    "/api/organizations/{organization_public_id}/provider-connection-actions/{action_public_id}/cancel",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "provider_connection_actions + event-driven cancellation signal",
    tenant="organization_public_id",
    req="ProviderConnectionActionCancel",
    res="ProviderConnectionActionAccepted",
)
_c(
    "GET",
    "/api/organizations/{organization_public_id}/provider-connection-actions/{action_public_id}/events",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "persisted provider action event cursor + in-process notification",
    tenant="organization_public_id",
    res="text/event-stream",
)
_c(
    "GET",
    "/api/organizations/{organization_public_id}/provider-connections/{public_id}/verifications",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "append-only provider_connection_verifications",
    tenant="organization_public_id",
    res="ProviderVerificationPage",
)
_c(
    "PUT",
    "/api/organizations/{organization_public_id}/provider-target-policies",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "organization_provider_target_policies",
    tenant="organization_public_id",
    req="CatalogTargetPolicyUpdate",
    res="CatalogTargetPolicy",
)
_c(
    "GET",
    "/api/organizations/{organization_public_id}/service-roles",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "finite Service Role registry + organization assignments + resolver",
    tenant="organization_public_id",
    res="ServiceRolePage",
)
_c(
    "PUT",
    "/api/organizations/{organization_public_id}/service-roles/{role_id}/assignment",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "organization_service_role_assignments",
    tenant="organization_public_id",
    req="ServiceRoleAssignmentUpdate",
    res="ServiceRoleAssignmentView",
)
_c(
    "DELETE",
    "/api/organizations/{organization_public_id}/service-roles/{role_id}/assignment",
    "user-session",
    "settings",
    "organization",
    "canonical",
    "organization_service_role_assignments",
    tenant="organization_public_id",
)

# --- canonical organization voice catalog + live SmallWebRTC sessions ---
_c(
    "GET",
    "/api/organizations/{organization_public_id}/voice/catalog/{capability}",
    "user-session",
    "voice",
    "organization",
    "canonical",
    "generated voice service catalog + provider readiness projections",
    tenant="organization_public_id",
    res="VoiceCatalogResponse",
)
_c(
    "GET",
    "/api/organizations/{organization_public_id}/voice/profiles",
    "user-session",
    "voice",
    "organization",
    "canonical",
    "voice_profiles + current verification/default projections",
    tenant="organization_public_id",
    res="VoiceProfilePage",
)
_c(
    "POST",
    "/api/organizations/{organization_public_id}/voice/profiles",
    "user-session",
    "voice",
    "organization",
    "canonical",
    "voice_profiles bound to current Service Role assignment revisions",
    tenant="organization_public_id",
    req="VoiceProfileCreateRequest",
    res="VoiceProfileResponse",
)
_c(
    "PATCH",
    "/api/organizations/{organization_public_id}/voice/profiles/{profile_public_id}",
    "user-session",
    "voice",
    "organization",
    "canonical",
    "revision-guarded voice_profiles",
    tenant="organization_public_id",
    req="VoiceProfilePatchRequest",
    res="VoiceProfileResponse",
)
_c(
    "DELETE",
    "/api/organizations/{organization_public_id}/voice/profiles/{profile_public_id}",
    "user-session",
    "voice",
    "organization",
    "canonical",
    "revision-guarded voice_profiles with durable-reference protection",
    tenant="organization_public_id",
    res="none",
)
_c(
    "PUT",
    "/api/organizations/{organization_public_id}/voice/default-profile",
    "user-session",
    "voice",
    "organization",
    "canonical",
    "organization_voice_profile_defaults",
    tenant="organization_public_id",
    req="VoiceDefaultUpdateRequest",
    res="VoiceDefaultResponse",
)
_c(
    "POST",
    "/api/organizations/{organization_public_id}/voice/profiles/{profile_public_id}/verify",
    "user-session",
    "voice",
    "organization",
    "canonical",
    "append-only voice_profile_verifications with event-driven progress",
    tenant="organization_public_id",
    req="VoiceProfileVerifyRequest",
    res="text/event-stream",
)
_c(
    "POST",
    "/api/organizations/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/voice-sessions",
    "user-session",
    "voice",
    "organization_project_session",
    "canonical",
    "in-process Pipecat voice sessions + canonical Service Role assignments",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="VoiceSessionCreate",
    res="VoiceSessionCreateResponse",
)
_c(
    "POST",
    "/api/organizations/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/voice-sessions/{voice_session_public_id}/reconnect",
    "user-session",
    "voice",
    "organization_project_session",
    "canonical",
    "one bounded reconnect episode + digest-only replacement offer",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="VoiceSessionReconnect",
    res="VoiceSessionCreateResponse",
)
_c(
    "POST",
    "/api/organizations/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/voice-sessions/{voice_session_public_id}/offer",
    "user-session",
    "voice",
    "organization_project_session",
    "canonical",
    "one-time authenticated SmallWebRTC offer exchange",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="SmallWebRTCRequest",
    res="SmallWebRTCAnswer",
)
_c(
    "PATCH",
    "/api/organizations/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/voice-sessions/{voice_session_public_id}/offer",
    "user-session",
    "voice",
    "organization_project_session",
    "canonical",
    "active SmallWebRTC peer ICE candidate exchange",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="SmallWebRTCPatchRequest",
    res="none",
)
_c(
    "DELETE",
    "/api/organizations/{organization_public_id}/projects/{project_public_id}/sessions/{session_hash}/voice-sessions/{voice_session_public_id}",
    "user-session",
    "voice",
    "organization_project_session",
    "canonical",
    "in-process Pipecat voice session lifecycle",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    res="VoiceSessionView",
)

# --- settings / themes / platform / archive / version (mixed canonical + legacy) ---
_c(
    "GET",
    "/api/settings",
    "user-session",
    "settings",
    "user",
    "canonical",
    "user_appearance_settings",
)
_c(
    "PATCH",
    "/api/settings",
    "user-session",
    "settings",
    "user",
    "canonical",
    "user_appearance_settings",
)
_c(
    "GET",
    "/api/settings/schema",
    "user-session",
    "settings",
    "user",
    "canonical",
    "workbench settings schema",
)
_c(
    "GET",
    "/api/themes",
    "user-session",
    "theme",
    "user",
    "canonical",
    "user_appearance_settings + built-in theme catalog",
)
_c("POST", "/api/open-path", "platform-operator", "platform", "global", "legacy", "host platform")
_c("GET", "/api/platform", "user-session", "platform", "global", "legacy", "host platform")
_c(
    "GET",
    "/api/local-runtime/access",
    "user-session",
    "platform-operator",
    "global",
    "legacy",
    "platform operator gate",
)
_c(
    "GET",
    "/api/local-runtime/voice/config",
    "user-session",
    "platform-operator",
    "global",
    "legacy",
    "platform_voice_configs",
)
_c(
    "PUT",
    "/api/local-runtime/voice/config",
    "user-session",
    "platform-operator",
    "global",
    "legacy",
    "platform_voice_configs",
    req="PlatformVoiceConfigUpdate",
    res="PlatformVoiceConfig",
)
_c(
    "GET",
    "/api/local-runtime/visual-manifest",
    "user-session",
    "platform-operator",
    "global",
    "legacy",
    "visual manifest namespace",
)
_c(
    "PUT",
    "/api/local-runtime/visual-manifest",
    "user-session",
    "platform-operator",
    "global",
    "legacy",
    "visual manifest namespace",
)
_c(
    "GET",
    "/api/voice/status",
    "user-session",
    "agent-runtime",
    "user",
    "canonical",
    "platform_voice_configs",
    res="VoiceRuntimeStatus",
)
_c(
    "POST",
    "/api/voice/transcribe",
    "user-session",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "external providers + platform_voice_configs",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="VoiceTranscribeRequest",
    res="VoiceTranscribeResult",
)
_c(
    "POST",
    "/api/voice/speak",
    "user-session",
    "agent-runtime",
    "organization_project_session",
    "canonical",
    "external providers + platform_voice_configs",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
    req="VoiceSpeakRequest",
    res="VoiceSpeakResult",
)
_c("POST", "/api/upload", "user-session", "archive", "global", "legacy", "R2 object storage")
_c(
    "GET",
    "/api/export",
    "user-session",
    "archive",
    "organization_project_session",
    "canonical",
    "scoped archive export",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c(
    "POST",
    "/api/import",
    "user-session",
    "archive",
    "organization_project_session",
    "canonical",
    "scoped archive import",
    tenant="organization_public_id",
    project="project_public_id",
    session="session_hash",
)
_c("GET", "/api/version_check", "user-session", "version", "global", "legacy", "package metadata")

# --- tasker authority bridge (Tasks pilot) ---
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/tasker/assets/{asset_id}",
    "user-session",
    "projects",
    "project",
    "canonical",
    "tasker_authority",
    tenant="organization_public_id",
    project="project_public_id",
)
_c(
    "GET",
    "/api/o/{organization_public_id}/projects/{project_public_id}/tasker/members",
    "user-session",
    "projects",
    "project",
    "canonical",
    "tasker_authority",
    tenant="organization_public_id",
    project="project_public_id",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/tasker/authorization-codes",
    "user-session",
    "projects",
    "project",
    "canonical",
    "tasker_authority",
    tenant="organization_public_id",
    project="project_public_id",
    res="MintedCode",
)
_c(
    "POST",
    "/api/tasker/authorization-codes/redeem",
    "service-bearer",
    "projects",
    "public",
    "internal",
    "tasker_authority",
    req="RedeemCode",
    res="TaskerContext",
)
_c(
    "GET",
    "/api/tasker/authority/ready",
    "service-bearer",
    "projects",
    "public",
    "internal",
    "tasker_authority",
)


# --- cloud inbox / local-runtime protocol (ACT-20261215) ---
_c(
    "POST",
    "/api/runtime/v1/hosts/enroll",
    "public",
    "agent-runtime",
    "runtime",
    "canonical",
    "local_runtime_bindings + local_runtime_enrollments + runtime_hosts",
    req="RuntimeEnrollRequest",
    res="RuntimeHostEnrollment",
)
_c(
    "POST",
    "/api/runtime/v1/hosts/runtime-registrations",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "runtime_registrations + runtime_hosts + local_runtime_bindings",
    req="RuntimeRegistrationRequest",
    res="RuntimeRegistrationCredentials",
)
_c(
    "POST",
    "/api/runtime/v1/runtime-registrations/{runtime_registration_id}/refresh",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "runtime_tokens + runtime_registrations",
    req="RuntimeRefreshRequest",
    res="RuntimeRegistrationCredentials",
)
_c(
    "DELETE",
    "/api/runtime/v1/runtime-registrations/{runtime_registration_id}",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "runtime_registrations + runtime_tokens",
    res="RuntimeRegistrationRevoked",
)
_c(
    "POST",
    "/api/runtime/v1/runtime-registrations/{runtime_registration_id}/stage-attempts/claim",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "project_routine_stage_attempts + project_routine_run_stages + runtime_registrations",
    req="RuntimeClaimRequest",
    res="RuntimeStageAttempt",
)
_c(
    "POST",
    "/api/runtime/v1/stage-attempts/{attempt_id}/heartbeat",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "project_routine_stage_attempts + project_routine_run_stages",
    req="RuntimeFenceRequest",
    res="RuntimeStageAttempt",
)
_c(
    "POST",
    "/api/runtime/v1/stage-attempts/{attempt_id}/inbox/read",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "project_routine_run_messages + project_routine_message_deliveries",
    req="RuntimeInboxReadRequest",
    res="RuntimeInboxPage",
)
_c(
    "POST",
    "/api/runtime/v1/stage-attempts/{attempt_id}/messages",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "project_routine_run_messages + project_routine_message_deliveries + runtime_stream_events",
    req="RuntimePeerMessageRequest",
    res="RuntimePeerMessage",
)
_c(
    "POST",
    "/api/runtime/v1/stage-attempts/{attempt_id}/receipts",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "project_routine_message_receipts + project_routine_message_deliveries",
    req="RuntimeReceiptRequest",
    res="RuntimeReceipt",
)
_c(
    "POST",
    "/api/runtime/v1/stage-attempts/{attempt_id}/actions",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "project_routine_actions",
    req="RuntimeActionRequest",
    res="RuntimeAction",
)
_c(
    "GET",
    "/api/runtime/v1/runtime-registrations/{runtime_registration_id}/events",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "runtime_stream_events + runtime_registrations",
    res="RuntimeEventStream",
)
_c(
    "POST",
    "/api/o/{organization_public_id}/projects/{project_public_id}/routines/{routine_id}/runs/{run_id}/decisions",
    "user-session",
    "projects",
    "project",
    "canonical",
    "project_routine_decisions + project_routine_runs",
    tenant="organization_public_id",
    project="project_public_id",
    req="ProjectRoutineDecisionRequest",
    res="ProjectRoutineDecision",
)

_c(
    "POST",
    "/api/runtime/v1/stage-attempts/{attempt_id}/fail",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "project_routine_stage_attempts + project_routine_run_stages",
    req="RuntimeFailRequest",
    res="RuntimeAttemptTerminal",
)
_c(
    "POST",
    "/api/runtime/v1/stage-attempts/{attempt_id}/release",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "project_routine_stage_attempts + project_routine_run_stages",
    req="RuntimeReleaseRequest",
    res="RuntimeAttemptReleased",
)

_c(
    "POST",
    "/api/runtime/v1/stage-attempts/{attempt_id}/complete",
    "runtime-connection-bearer",
    "agent-runtime",
    "runtime",
    "canonical",
    "project_routine_stage_attempts + project_routine_artifacts + project_routine_handoffs + project_routine_run_stages",
    req="RuntimeCompleteRequest",
    res="RuntimeAttemptCompleted",
)
