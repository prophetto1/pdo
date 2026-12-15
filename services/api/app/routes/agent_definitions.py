"""Repository-local PDO agent definitions and invocation routes.

The attached repository's ``.pdo`` tree is authoritative for durable agent
identity, configuration, instructions, and private memory. PostgreSQL is the
tenant-scoped query/runtime index and is repaired only through an authorized
mutation boundary.
"""

from __future__ import annotations

import logging
import os
import stat
from datetime import UTC, datetime
from hashlib import sha256
from time import perf_counter
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError

from app.agent_capabilities import (
    ResolvedAgentRuntime,
    composed_agent_capability_catalog,
    public_agent_capability_catalog,
)
from app.agent_harnesses import (
    DIRECT_HARNESS_ID,
    SERVER_OWNED_AGENT_HARNESS_IDS,
    canonical_agent_harness_id,
)
from app.agent_execution_options import (
    Binding, ExecutionOptionsDiagnostics, ExecutionOptionsError, NATIVE_BINDING, OptionOwners, enumerate_execution_options,
    evaluate_execution_binding, iter_provider_execution_options,
    provider_resolution_status, resolve_provider_runtime, validate_execution_selection,
)
from app.agent_setup_presets import (
    PresetId,
    SetupPresetHost,
    SetupPresetsResponse,
    allows_new_binding,
    build_setup_presets,
    enabled_setup_presets,
    is_glm_standard_connection,
    requires_preset_release,
)
from app.auth.tenancy import (
    ProjectContext,
    require_project_write_role,
    require_project_writer,
    resolve_project_context,
)
from app.codex_account_setup import (
    AccountScope, CodexAccountSetup, CodexAccountView, CodexSignInBusy, CodexSignInRequest, probe_codex_account,
)
from app.local_runtime_gateway.frames import STALE_AFTER_SECONDS
from app.observability import get_tracer
from app.pdo_repository import (
    PdoRepositoryError,
    agent_manifest_bytes,
    agent_manifest_sha256,
    discover_agent_bundles,
    load_pdo_repository_state,
    read_pdo_repository_identity,
    restore_agent_bundle_manifest,
    update_agent_bundle_runtime_binding,
)
from app.session_scope import SessionScopeError, build_session_scope
from app.settings import get_settings
from app.provider_resolution import (
    ProviderResolutionError,
    resolve_persisted_agent_llm,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/o/{organization_public_id}/projects/{project_public_id}/agent-definitions",
    tags=["agent-definitions"],
)


class ExecutionSelectionRequest(BaseModel):
    execution_option_id: str | None = Field(
        default=None, pattern=r"^(?:native\.openai\.codex-default|provider\.[0-9a-f]{64})$",
    )
    expected_execution_revision: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")

    @model_validator(mode="after")
    def require_selection_pair(self):
        if (self.execution_option_id is None) != (self.expected_execution_revision is None):
            raise ValueError("execution_options.invalid_selection: supply both option ID and revision")
        return self


class AgentDefinitionCreateRequest(ExecutionSelectionRequest):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=63,
        pattern=r"^[a-z][a-z0-9_-]{0,62}$",
    )
    label: str | None = Field(default=None, max_length=200)
    role: Literal["worker", "manager", "principal"] = "worker"
    provider: str = Field(min_length=1, max_length=128)
    connection_id: str = Field(min_length=1, max_length=120)
    model: str = Field(min_length=1, max_length=256)
    variant_id: str | None = Field(
        default=None,
        max_length=128,
        pattern=r"^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$",
    )
    harness_id: str = Field(min_length=1, max_length=120)
    voice_profile_public_id: str | None = Field(
        default=None,
        max_length=160,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$",
    )
    instruction: str | None = Field(default=None, max_length=100_000)
    description: str | None = Field(default=None, max_length=2_000)
    setup_preset_id: PresetId | None = None


class AgentCapabilityProviderResponse(BaseModel):
    id: str
    label: str
    available: bool
    unavailable_reason: str | None = None
    reason_codes: list[str] = Field(default_factory=list)


class AgentCapabilityConnectionResponse(AgentCapabilityProviderResponse):
    provider_id: str
    kind: Literal[
        "subscription",
        "api",
        "subscription_runtime",
        "gateway",
        "local_runtime",
    ]


class AgentCapabilityModelResponse(AgentCapabilityProviderResponse):
    provider_ids: list[str]
    variants: list[str] = Field(default_factory=list)


class AgentCapabilityHarnessResponse(AgentCapabilityModelResponse):
    connection_kinds: list[
        Literal[
            "subscription",
            "api",
            "subscription_runtime",
            "gateway",
            "local_runtime",
        ]
    ]
    capabilities: dict[str, bool] | None = None


class AgentCapabilityDeprecationResponse(BaseModel):
    deprecated: bool
    replacement_paths: list[str]


class AgentExecutionBindingResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    connection_id: str
    connection_kind: Literal["subscription", "api", "subscription_runtime", "gateway", "local_runtime"]
    model: str
    variant_id: str | None
    harness_id: str


class AgentExecutionReadinessResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    installed: bool | None
    authentication: Literal["authenticated", "login_required", "unknown", "not_applicable"]
    runnable: Literal["ready", "unavailable", "unknown"]
    tools: Literal["verified", "unsupported", "unverified"]
    reason_codes: list[str]


class AgentModelDiscoveryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["cli", "api", "builtin", "none"]
    status: Literal["discovered", "default_only", "unavailable", "stale"]
    reason_code: str | None
    observed_at: str | None
    revision: str | None


class AgentExecutionOptionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option_id: str
    binding: AgentExecutionBindingResponse
    label: str
    selectable: bool
    readiness: AgentExecutionReadinessResponse
    model_discovery: AgentModelDiscoveryResponse


class AgentCapabilityCatalogResponse(BaseModel):
    catalog_version: int
    execution_options_version: Literal[1]
    execution_options: list[AgentExecutionOptionResponse]
    catalog_composition_revision: str | None = None
    providers: list[AgentCapabilityProviderResponse]
    connections: list[AgentCapabilityConnectionResponse]
    models: list[AgentCapabilityModelResponse]
    harnesses: list[AgentCapabilityHarnessResponse]
    truncated: bool = False
    deprecation: AgentCapabilityDeprecationResponse | None = None


class NativeExecutionOptionV2(AgentExecutionOptionResponse):
    kind: Literal["native"]
    execution_revision: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class ProviderExecutionBindingV2(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str
    connection_id: str
    connection_kind: Literal["api", "subscription_runtime", "gateway", "local_runtime"] | None
    model: str
    variant_id: str | None
    harness_id: str


class ProviderExecutionReadinessV2(BaseModel):
    model_config = ConfigDict(extra="forbid")
    installed: bool | None
    authentication: Literal["verified", "unknown", "unavailable"]
    runnable: Literal["verified", "unknown", "unavailable"]
    tools: Literal["unsupported", "unverified"]
    reason_codes: list[str]


class ProviderModelDiscoveryV2(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["catalog"]
    status: Literal["cataloged", "unavailable"]
    reason_code: str | None
    observed_at: None
    revision: str | None


class ProviderExecutionEvidenceV2(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connection_version: int | None
    catalog_composition_revision: str | None
    descriptor_revision: str | None
    target_fingerprint: str | None
    adapter_id: str | None
    adapter_hash: str | None
    runtime_revision: str | None
    readiness_verification_public_id: str | None
    purpose: Literal["agent.create", "agent.reconcile"]
    harness_id: str


class ProviderExecutionOptionV2(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["provider"]
    option_id: str = Field(pattern=r"^provider\.[0-9a-f]{64}$")
    execution_revision: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    binding: ProviderExecutionBindingV2
    label: str
    selectable: bool
    readiness: ProviderExecutionReadinessV2
    model_discovery: ProviderModelDiscoveryV2
    evidence: ProviderExecutionEvidenceV2
    legacy_harness_id: str | None = None


ExecutionOptionV2 = Annotated[
    NativeExecutionOptionV2 | ProviderExecutionOptionV2, Field(discriminator="kind"),
]


class ExecutionOptionsPageV2(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int
    complete: bool
    next_cursor: str | None


class ExecutionOptionsResponseV2(BaseModel):
    model_config = ConfigDict(extra="forbid")
    execution_options_version: Literal[2]
    purpose: Literal["create", "rebind"]
    catalog_revision: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    execution_options: list[ExecutionOptionV2]
    selected_option: ExecutionOptionV2 | None
    page: ExecutionOptionsPageV2


class AgentDefinitionResponse(BaseModel):
    id: str
    organization_public_id: str
    project_id: str
    public_id: str
    name: str
    label: str
    description: str
    role: str = "worker"
    agent_type: str = "project-agent"
    permissions: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    restrictions: list[str] = Field(default_factory=list)
    provider: str = "codex"
    connection_id: str = "legacy"
    connection_kind: str = "legacy"
    model: str = ""
    variant_id: str | None = None
    harness_id: str = "legacy"
    voice_profile_public_id: str | None = None
    personal_memory_backend: str = "local"
    lifecycle_state: str
    created_at: float
    updated_at: float
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class AgentRuntimeBindingUpdateRequest(ExecutionSelectionRequest):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    expected_manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    provider: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$",
    )
    connection_id: str = Field(pattern=r"^(?:pc_[a-f0-9]{32}|openai-subscription)$")
    model: str = Field(min_length=1, max_length=256)
    variant_id: str | None = Field(
        default=None,
        max_length=128,
        pattern=r"^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$",
    )
    harness_id: Literal[
        "direct",
        "codex",
        "codex-native",
        "grok-build",
        "openclaw",
        "deepseek-harness",
        "provider-chat",
    ]


class AgentRuntimeBindingUpdateResponse(AgentDefinitionResponse):
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    effective_on_next_launch: Literal[True] = True


class AgentRuntimeBindingCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    candidate_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    label: str = Field(min_length=1, max_length=1024)
    provider: str = Field(min_length=1, max_length=128)
    connection_id: str = Field(pattern=r"^pc_[a-f0-9]{32}$")
    connection_kind: Literal["api", "subscription_runtime", "gateway", "local_runtime"]
    model: str = Field(min_length=1, max_length=256)
    variant_id: str | None = Field(default=None, max_length=128)
    harness_id: Literal[
        "direct",
        "codex",
        "grok-build",
        "openclaw",
        "deepseek-harness",
        "provider-chat",
    ]
    adapter_id: str = Field(min_length=1, max_length=128)
    runtime_revision: str = Field(min_length=1, max_length=256)


class AgentRuntimeBindingCandidateListResponse(BaseModel):
    catalog_composition_revision: str = Field(min_length=1, max_length=256)
    items: list[AgentRuntimeBindingCandidate]


class AgentDefinitionListResponse(BaseModel):
    items: list[AgentDefinitionResponse]


class AgentProfileAccess(BaseModel):
    model_config = ConfigDict(extra="forbid")
    can_read_instructions: bool
    can_update_runtime: bool


class AgentProfileResponse(AgentDefinitionResponse):
    """Instruction text belongs only to this authorized, individual detail read."""

    instruction: str | None
    access: AgentProfileAccess


class RuntimeBindingResponse(BaseModel):
    instance_name: str
    process_id: int | None
    vscode_pid: int | None
    health_port: int | None
    updated_at: float


def _store(request: Request):
    store = getattr(request.app.state, "agent_definition_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="agent definition store is not configured")
    return store


def _identity(request: Request):
    store = getattr(request.app.state, "identity_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="identity store is not configured")
    return store


def _repository_store(request: Request):
    store = getattr(request.app.state, "repository_catalog_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="repository catalog store is not configured")
    return store


def _require_local_runtime(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(
            status_code=403,
            detail="repository agent operations require the loopback runtime",
        )


def _project_repository_root(request: Request, ctx: ProjectContext) -> str:
    repository_paths = _repository_store(request).list_project_repository_paths(ctx.organization_id)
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


def _repository_agent_items(
    request: Request,
    ctx: ProjectContext,
    *,
    allow_unattached: bool = False,
    reconcile: bool = False,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Load repository-authoritative agents, optionally repairing the DB index.

    Ordinary reads materialize directly from validated ``.pdo`` bundles and do
    not mutate PostgreSQL. Reconciliation is reserved for editor-authorized
    mutation routes so it receives normal authorization and CSRF protection.
    """

    repository_paths = _repository_store(request).list_project_repository_paths(ctx.organization_id)
    repository_root = repository_paths.get(str(ctx.project_id))
    if not repository_root:
        if allow_unattached:
            return None, []
        raise HTTPException(
            status_code=409,
            detail={
                "code": "pdo_repository_not_attached",
                "message": "project has no available attached local repository",
            },
        )
    try:
        bundles = discover_agent_bundles(
            repository_root,
            organization_public_id=ctx.organization_public_id,
            project_public_id=ctx.project_public_id,
            repair_index=False,
        )
        if not reconcile:
            items = [_read_only_repository_item(bundle) for bundle in bundles]
        else:
            indexed = _store(request).list_for_project(
                organization_id=ctx.organization_id,
                project_id=ctx.project_id,
            )
            by_id = {item["public_id"]: item for item in indexed}
            index_matches_repository = set(by_id) == {
                bundle.agent_id for bundle in bundles
            } and all(
                by_id[bundle.agent_id].get("repository_agent_path")
                == f".pdo/agents/{bundle.agent_id}"
                and by_id[bundle.agent_id].get("manifest_sha256") == agent_manifest_sha256(bundle)
                for bundle in bundles
            )
            if not index_matches_repository:
                for bundle in bundles:
                    _validate_repository_provider_binding(request, ctx, bundle.manifest)
                items = _store(request).reconcile_repository_agents(
                    organization_id=ctx.organization_id,
                    project_id=ctx.project_id,
                    bundles=bundles,
                    created_by_user_id=ctx.user_id,
                )
            else:
                items = [
                    _read_only_repository_item(bundle, indexed=by_id[bundle.agent_id])
                    for bundle in bundles
                ]
    except PdoRepositoryError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "pdo_agent_index_conflict",
                "message": str(exc),
            },
        ) from exc
    return repository_root, items


def _validate_repository_provider_binding(
    request: Request,
    ctx: ProjectContext,
    manifest: dict[str, Any],
) -> None:
    """Re-derive canonical provider readiness before indexing mutable repo state."""

    if str(manifest.get("harness_id") or "") not in SERVER_OWNED_AGENT_HARNESS_IDS:
        return
    resolver = getattr(request.app.state, "provider_connection_resolver", None)
    if resolver is None:
        raise PdoRepositoryError(
            "provider.resolver_unavailable",
            "The provider resolver is unavailable for repository reconciliation.",
        )
    try:
        resolve_persisted_agent_llm(
            resolver,
            organization_id=ctx.organization_id,
            user_id=ctx.user_id,
            project_id=ctx.project_id,
            manifest=manifest,
            purpose="agent.reconcile",
        )
    except (ProviderResolutionError, ValueError) as exc:
        code = getattr(exc, "code", "provider.persisted_target_invalid")
        raise PdoRepositoryError(
            str(code),
            "The persisted provider target is no longer eligible for this project.",
        ) from exc


def _manifest_epoch(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _read_only_repository_item(
    bundle,
    *,
    indexed: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Materialize one public-list item without relying on or changing the DB index."""

    manifest = bundle.manifest
    harness = manifest["harness"]
    item = dict(indexed or {})
    item.update(
        {
            "public_id": bundle.agent_id,
            "name": bundle.name,
            "label": manifest["label"],
            "description": manifest["description"],
            "role": manifest["role"],
            "agent_type": manifest["agent_type"],
            "permissions": list(manifest["permissions"]),
            "capabilities": list(manifest["capabilities"]),
            "tools": list(manifest["tools"]),
            "skills": list(manifest["skills"]),
            "restrictions": list(manifest["restrictions"]),
            "provider": manifest["provider"],
            "connection_id": manifest["connection_id"],
            "connection_kind": manifest["connection_kind"],
            "model": manifest["model"],
            "variant_id": manifest.get("variant_id"),
            "harness_id": manifest["harness_id"],
            "voice_profile_public_id": manifest.get("voice_profile_public_id"),
            "instruction_path": str(bundle.instructions_path),
            "personal_db_path": str(bundle.memory_db_path),
            "personal_memory_backend": "local",
            "personal_memory_ref": str(bundle.memory_db_path),
            "instruction_object_key": "",
            "repository_agent_path": f".pdo/agents/{bundle.agent_id}",
            "manifest_sha256": agent_manifest_sha256(bundle),
            "cli_base": harness["cli_base"],
            "launch_profile_id": harness["launch_profile_id"],
            "transport": harness["transport"],
            "lifecycle_state": manifest["lifecycle_state"],
            "created_at": _manifest_epoch(manifest["created_at"]),
            "updated_at": _manifest_epoch(manifest["updated_at"]),
        }
    )
    return item


def _tracer():
    try:
        from app.observability import get_tracer

        return get_tracer()
    except Exception:
        return None


def _meter_counter(name: str, description: str):
    try:
        from app.observability import get_meter

        return get_meter().create_counter(name, description=description)
    except Exception:
        return None


def _public_definition(item: dict[str, Any], ctx: ProjectContext) -> AgentDefinitionResponse:
    public = dict(item)
    public["id"] = public["public_id"]
    public["organization_public_id"] = ctx.organization_public_id
    public["project_id"] = ctx.project_public_id
    public.pop("organization_id", None)
    public.pop("created_by_user_id", None)
    public.pop("instruction_path", None)
    public.pop("personal_db_path", None)
    public.pop("personal_memory_ref", None)
    public.pop("instruction_object_key", None)
    public.pop("repository_agent_path", None)
    return AgentDefinitionResponse.model_validate(public)


def _profile_instruction(bundle) -> str:
    # Creation accepts 100,000 characters and appends one LF to nonempty text.
    # The read cap accommodates the full UTF-8 contract without unbounded I/O.
    maximum_bytes = 400_001
    path = bundle.instructions_path
    try:
        before = path.stat(follow_symlinks=False)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or getattr(before, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ValueError("unsafe instructions")
        with path.open("rb") as source:
            opened = os.fstat(source.fileno())
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise ValueError("instruction identity changed")
            body = source.read(maximum_bytes + 1)
        after = path.stat(follow_symlinks=False)
        if ((after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                or len(body) > maximum_bytes):
            raise ValueError("instruction snapshot changed or exceeds limit")
        value = body.decode("utf-8")
        if len(value) > 100_001:
            raise ValueError("instruction character limit")
        return value
    except (OSError, UnicodeError, ValueError) as error:
        raise PdoRepositoryError(
            "pdo_agent_instructions_unavailable",
            "The saved agent instructions are unavailable or exceed the supported limit.",
        ) from error


@router.get("/{agent_public_id}/profile", response_model=AgentProfileResponse)
def get_agent_profile(
    agent_public_id: str,
    request: Request,
    response: Response,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_local_runtime(request)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    try:
        # This loader validates existing state only: no initialization, repair,
        # DB index reconciliation or private-memory read is part of a GET.
        state = load_pdo_repository_state(_project_repository_root(request, ctx))
        if (state.manifest["organization_public_id"], state.manifest["project_public_id"]) != (
            ctx.organization_public_id, ctx.project_public_id,
        ):
            raise PdoRepositoryError("pdo_project_binding_mismatch", "The repository PDO manifest is incompatible.")
        bundle = next((item for item in state.agents if item.agent_id == agent_public_id), None)
        if bundle is None:
            raise HTTPException(status_code=404, detail="not found")
        can_edit = ctx.project_membership_role in {"owner", "editor"}
        definition = _public_definition(_read_only_repository_item(bundle), ctx)
        return AgentProfileResponse(
            **definition.model_dump(),
            instruction=_profile_instruction(bundle) if can_edit else None,
            access=AgentProfileAccess(can_read_instructions=can_edit, can_update_runtime=can_edit),
        )
    except PdoRepositoryError as error:
        raise HTTPException(status_code=409, detail={"code": error.code, "message": error.detail}) from error


def _provider_resolution_status(code: str) -> int:
    return provider_resolution_status(code)


def _option_owners(request: Request, *, catalog_display: bool = False) -> OptionOwners:
    return OptionOwners(
        catalog=getattr(request.app.state, "provider_catalog_service", None),
        connection_store=getattr(request.app.state, "provider_connection_store", None),
        resolver=getattr(request.app.state, "provider_connection_resolver", None),
        enabled=(bool(getattr(request.app.state, "provider_catalog_enabled", False))
                 if catalog_display else True),
    )


def _option_http_error(error: ExecutionOptionsError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail={
        "code": error.code,
        "message": "The requested execution selection is unavailable or has changed.",
        "retryable": error.retryable,
    })


def _setup_release(request: Request) -> tuple[frozenset[str], frozenset[str]]:
    settings = get_settings()
    configured = enabled_setup_presets(settings.add_agent_presets)
    provider_available = (
        settings.provider_api_runtime_enabled
        and settings.provider_chat_harness_enabled
        and getattr(request.app.state, "provider_catalog_enabled", False)
        and getattr(request.app.state, "provider_chat_runtime_available", False)
    )
    return configured, configured if provider_available else configured - {"glm"}


def _require_setup_project(request: Request, ctx: ProjectContext) -> str:
    require_project_writer(ctx.project_membership_role)
    root = _project_repository_root(request, ctx)
    try:
        attached = read_pdo_repository_identity(root)
    except PdoRepositoryError:
        attached = None
    if attached != (ctx.organization_public_id, ctx.project_public_id):
        raise HTTPException(status_code=409, detail={
            "code": "pdo_repository_not_attached",
            "message": "This project needs its attached local repository.",
        })
    return root


def _scoped_option_connection(ctx: ProjectContext, owners: OptionOwners, connection_id: str):
    owners.require_provider()
    connection = owners.connection_store.get(ctx.organization_id, connection_id)
    if connection is None or connection.organization_id != ctx.organization_id:
        raise ExecutionOptionsError("provider.connection_not_found", 404)
    return connection


def _require_released_binding(
    ctx: ProjectContext, owners: OptionOwners, binding: Binding, *,
    active: frozenset[str], preset_id: str | None, purpose: Literal["create", "rebind"],
) -> None:
    connection = None
    if "glm" in active and (
        preset_id == "glm" or (purpose == "rebind" and binding.provider == "zai")
    ):
        connection = _scoped_option_connection(ctx, owners, binding.connection_id)
    if not allows_new_binding(binding, connection, enabled=active, preset_id=preset_id, purpose=purpose):
        raise ExecutionOptionsError("agent_setup.pairing_unavailable")


def _setup_host(request: Request, ctx: ProjectContext, *, configured: bool) -> SetupPresetHost:
    if not configured:
        return SetupPresetHost()
    attachment: Literal["attached", "required"] = "attached"
    try:
        _require_setup_project(request, ctx)
    except HTTPException as error:
        if error.status_code != 409 or not isinstance(error.detail, dict) or error.detail.get("code") != (
            "pdo_repository_not_attached"
        ):
            raise
        attachment = "required"
    store = getattr(request.app.state, "local_runtime_binding_store", None)
    if store is None:
        return SetupPresetHost(attachment=attachment)

    bindings = store.list_bindings(organization_id=ctx.organization_id, project_id=ctx.project_id)
    now = datetime.now(UTC)
    states = set()
    for binding in bindings:
        if binding.status != "active":
            continue
        connected = binding.last_connected_at
        disconnected = binding.last_disconnected_at
        if connected is None:
            states.add("waiting")
        elif disconnected is not None and disconnected >= connected:
            states.add("offline")
        else:
            contact = max(connected, binding.last_seen_at or connected)
            age = (now - contact).total_seconds()
            states.add("connected" if 0 <= age < STALE_AFTER_SECONDS else "stale")
    for state in ("connected", "waiting", "stale", "offline"):
        if state in states:
            return SetupPresetHost(attachment=attachment, enrollment=state)
    return SetupPresetHost(attachment=attachment, enrollment="unbound")


@router.get("/setup-presets", response_model=SetupPresetsResponse)
def get_setup_presets(
    request: Request, response: Response,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> SetupPresetsResponse:
    _require_local_runtime(request)
    require_project_writer(ctx.project_membership_role)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    started = perf_counter()
    outcome = "unavailable"
    try:
        with get_tracer().start_as_current_span(
            "pdo.agent_setup.presets.read", record_exception=False, set_status_on_exception=False,
        ) as span:
            try:
                configured, active = _setup_release(request)
                host = _setup_host(request, ctx, configured=bool(configured))
                owners = _option_owners(request, catalog_display=True)
                glm_has_connection = False
                if host.attachment == "attached" and "glm" in active:
                    owners.require_provider()
                    glm_has_connection = any(
                        row.organization_id == ctx.organization_id and is_glm_standard_connection(row)
                        and row.enabled and row.status == "connected"
                        for row in owners.connection_store.list(ctx.organization_id)
                    )
                result = build_setup_presets(
                    configured, active, can_manage=ctx.organization_membership_role == "owner",
                    codex_installed=host.attachment == "attached" and "codex" in active and owners.installed("codex"),
                    glm_has_connection=glm_has_connection, host=host,
                )
                outcome = "ok" if result.enabled else "disabled"
                return result
            except HTTPException as error:
                outcome = "attachment_unavailable" if error.status_code == 409 else "denied"
                raise
            finally:
                span.set_attribute("pdo.agent_setup.result", outcome)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=503, detail={
            "code": "agent_setup.unavailable",
            "message": "Agent setup is temporarily unavailable.",
        }) from error
    finally:
        try:
            from app.observability import get_meter

            get_meter().create_histogram("pdo.agent_setup.presets.duration_ms", unit="ms").record(
                (perf_counter() - started) * 1_000, {"result": outcome},
            )
        except Exception:
            # A telemetry configuration error cannot change the setup decision.
            pass


def _codex_setup_context(
    request: Request, response: Response,
    ctx: ProjectContext = Depends(resolve_project_context),
) -> tuple[CodexAccountSetup, AccountScope]:
    _require_local_runtime(request)
    _require_setup_project(request, ctx)
    if "codex" not in _setup_release(request)[1]:
        raise HTTPException(status_code=404, detail="not found")
    setup = getattr(request.app.state, "codex_account_setup", None)
    if setup is None:
        raise HTTPException(status_code=503, detail="Codex account setup is unavailable")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    return setup, (str(ctx.organization_id), str(ctx.project_id), str(ctx.user_id))


@router.get("/setup-presets/codex/account", response_model=CodexAccountView)
async def get_codex_setup_account(
    context: tuple[CodexAccountSetup, AccountScope] = Depends(_codex_setup_context),
) -> CodexAccountView:
    setup, scope = context
    return await setup.status(scope)


@router.post("/setup-presets/codex/sign-in", response_model=CodexAccountView)
async def start_codex_setup_sign_in(
    body: CodexSignInRequest,
    context: tuple[CodexAccountSetup, AccountScope] = Depends(_codex_setup_context),
) -> CodexAccountView:
    setup, scope = context
    try:
        return await setup.start(scope, body.method)
    except CodexSignInBusy as error:
        raise HTTPException(status_code=409, detail={
            "code": "agent_setup.codex_sign_in_active",
            "message": "Codex sign-in is already in progress on this computer.",
        }) from error


@router.delete("/setup-presets/codex/sign-in/{attempt_id}", response_model=CodexAccountView)
async def cancel_codex_setup_sign_in(
    attempt_id: str,
    context: tuple[CodexAccountSetup, AccountScope] = Depends(_codex_setup_context),
) -> CodexAccountView:
    setup, scope = context
    view = await setup.cancel(scope, attempt_id)
    if view is None:
        raise HTTPException(status_code=404, detail="not found")
    return view


def _resolved_agent_runtime_from_plan(plan: Any, *, harness_id: str) -> ResolvedAgentRuntime:
    try:
        return resolve_provider_runtime(plan, harness_id, OptionOwners())
    except ExecutionOptionsError as error:
        raise _option_http_error(error) from error


def _eligible_runtime_binding_candidates(
    request: Request, ctx: ProjectContext,
) -> AgentRuntimeBindingCandidateListResponse:
    owners = _option_owners(request)
    if owners.resolver is None or owners.catalog is None or owners.connection_store is None:
        raise HTTPException(status_code=503, detail={
            "code": "provider.binding_candidates_unavailable",
            "message": "Executable runtime-binding candidates are unavailable.", "retryable": True,
        })
    candidates = []
    _configured, active = _setup_release(request)
    # Legacy budgets count eligible results only. In particular there is no v2
    # raw-tuple cap here, even if many canonical resolutions are rejected.
    for evaluated in iter_provider_execution_options(
        ctx, "rebind", owners, harness_id=DIRECT_HARNESS_ID, legacy_connected_only=True,
        option_allowed=lambda binding, connection: allows_new_binding(
            binding, connection, enabled=active, preset_id=None, purpose="rebind",
        ),
    ):
        if not evaluated.public["selectable"]:
            continue
        option = evaluated.public
        binding, evidence = option["binding"], option["evidence"]
        identity = ":".join((binding["connection_id"], evidence["target_fingerprint"],
                             evidence["adapter_id"], binding["harness_id"]))
        candidates.append(AgentRuntimeBindingCandidate(
            candidate_id=sha256(identity.encode("utf-8")).hexdigest(), label=evaluated.legacy_label,
            provider=binding["provider"], connection_id=binding["connection_id"],
            connection_kind=binding["connection_kind"], model=binding["model"],
            variant_id=binding["variant_id"], harness_id=binding["harness_id"],
            adapter_id=evidence["adapter_id"], runtime_revision=evidence["runtime_revision"],
        ))
        if len(candidates) > 2_000:
            raise HTTPException(status_code=409, detail={
                "code": "provider.binding_candidate_set_too_large",
                "message": "Narrow the connected provider set before editing bindings.",
            })
    candidates.sort(key=lambda item: (item.label.casefold(), item.candidate_id))
    return AgentRuntimeBindingCandidateListResponse(
        catalog_composition_revision=owners.catalog.composition_revision(), items=candidates,
    )


def _resolve_binding_runtime(
    request: Request, body: Any, ctx: ProjectContext, *, purpose: Literal["create", "rebind"],
    current: dict[str, Any] | None = None,
) -> ResolvedAgentRuntime:
    try:
        binding = Binding(
            body.provider, body.connection_id, body.model, body.variant_id, body.harness_id,
        )
        preset_id = getattr(body, "setup_preset_id", None)
        owners = _option_owners(request)
        saved_binding = (
            Binding(current["provider"], current["connection_id"], current["model"],
                    current.get("variant_id"), current["harness_id"]).canonical()
            if current is not None and requires_preset_release(binding) else None
        )
        if saved_binding != binding.canonical():
            _configured, active = _setup_release(request)
            _require_released_binding(ctx, owners, binding, active=active, preset_id=preset_id, purpose=purpose)
        evaluated = evaluate_execution_binding(ctx, binding, purpose, owners)
        return validate_execution_selection(
            evaluated, body.execution_option_id, body.expected_execution_revision,
            conflict_on_readiness_change=preset_id is not None,
        )
    except ExecutionOptionsError as error:
        # Preserve the established bad-native-tuple create status. The reviewed
        # missing-PATH gate is intentionally shared by native create/rebind.
        if purpose == "create" and error.code == "execution_options.native_binding_invalid":
            error = ExecutionOptionsError(error.code, 400)
        raise _option_http_error(error) from error


def _resolve_create_runtime(
    request: Request, body: AgentDefinitionCreateRequest, ctx: ProjectContext,
) -> ResolvedAgentRuntime:
    return _resolve_binding_runtime(request, body, ctx, purpose="create")


def _record_execution_options_diagnostic(
    diagnostic: ExecutionOptionsDiagnostics, response: Response, *, http_status: int,
    cursor_present: bool, preset_id: PresetId | None = None, connection_filter: bool = False,
) -> None:
    """One fixed-field summary using the configured tracer; never log row data."""
    try:
        values = diagnostic.summary()
        marker = uuid4().hex
        attributes = {f"pdo.execution_options.{key}": value for key, value in values.items()}
        attributes.update({
            "pdo.execution_options.schema_version": 1,
            "pdo.execution_options.correlation": marker,
            "pdo.execution_options.cursor_present": cursor_present,
            "http.response.status_code": http_status,
        })
        if preset_id is not None:
            attributes["pdo.execution_options.setup_preset_id"] = preset_id
            attributes["pdo.execution_options.connection_filter"] = connection_filter
        # No per-tuple export and no new exporter/configuration. The timing
        # excludes this final export and FastAPI response serialization.
        with get_tracer().start_as_current_span(
            "pdo.execution_options.summary", attributes=attributes,
            record_exception=False, set_status_on_exception=False,
        ) as span:
            recording = span.is_recording()
        if recording and http_status == 200:
            entry = f'pdo_execution_options;dur={values["request_ms"]:.3f};desc="{marker}"'
            previous = response.headers.get("Server-Timing")
            response.headers["Server-Timing"] = f"{previous}, {entry}" if previous else entry
    except Exception:
        # Diagnostic/export failure must not replace the original API outcome.
        # Do not render exception text or falsely advertise a matching summary.
        return


@router.get("/execution-options", response_model=ExecutionOptionsResponseV2)
def get_execution_options(
    request: Request,
    response: Response,
    purpose: Literal["create", "rebind"],
    agent_public_id: str | None = Query(default=None, min_length=1, max_length=160),
    provider: str | None = Query(default=None, min_length=1, max_length=128),
    harness_id: str | None = Query(default=None, min_length=1, max_length=120),
    setup_preset_id: Annotated[PresetId | None, Query()] = None,
    connection_id: Annotated[str | None, Query(min_length=1, max_length=120)] = None,
    limit: int = Query(default=100, ge=1, le=200),
    cursor: str | None = Query(default=None, min_length=1, max_length=4096),
    selected_provider: str | None = Query(default=None, min_length=1, max_length=128),
    selected_connection_id: str | None = Query(default=None, min_length=1, max_length=120),
    selected_model: str | None = Query(default=None, min_length=1, max_length=256),
    selected_variant_id: str | None = Query(default=None, min_length=1, max_length=128),
    selected_harness_id: str | None = Query(default=None, min_length=1, max_length=120),
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_local_runtime(request)
    diagnostic = ExecutionOptionsDiagnostics()
    diagnostic_status = 0  # Interrupted before an HTTP disposition is known.
    try:
        _configured, active = _setup_release(request)
        owners = _option_owners(request, catalog_display=True)
        if connection_id is not None and setup_preset_id is None:
            raise ExecutionOptionsError("execution_options.invalid_request")
        if setup_preset_id is not None:
            if purpose != "create":
                raise ExecutionOptionsError("execution_options.invalid_request")
            _require_setup_project(request, ctx)
            if setup_preset_id not in active:
                raise ExecutionOptionsError("agent_setup.preset_unavailable")
            expected_provider, expected_harness = (
                ("openai", "codex-native") if setup_preset_id == "codex" else ("zai", "direct")
            )
            if provider not in (None, expected_provider) or (
                harness_id is not None and canonical_agent_harness_id(harness_id) != expected_harness
            ):
                raise ExecutionOptionsError("agent_setup.pairing_unavailable")
            if connection_id is not None:
                if setup_preset_id == "codex" and connection_id != NATIVE_BINDING.connection_id:
                    raise ExecutionOptionsError("agent_setup.pairing_unavailable")
                if setup_preset_id == "glm" and not is_glm_standard_connection(
                    _scoped_option_connection(ctx, owners, connection_id),
                ):
                    raise ExecutionOptionsError("agent_setup.pairing_unavailable")
            provider, harness_id = expected_provider, expected_harness
        selected = None
        required_selection = (selected_provider, selected_connection_id, selected_model, selected_harness_id)
        any_selection = any(value is not None for value in (*required_selection, selected_variant_id))
        if purpose == "rebind":
            if agent_public_id is None or any_selection:
                raise ExecutionOptionsError("execution_options.invalid_request")
            _root, items = _repository_agent_items(request, ctx, reconcile=False)
            current = next((item for item in items if item["public_id"] == agent_public_id), None)
            if current is None:
                raise HTTPException(status_code=404, detail="not found")
            selected = Binding(current["provider"], current["connection_id"], current["model"],
                               current.get("variant_id"), current["harness_id"])
        else:
            if agent_public_id is not None or (any_selection and any(value is None for value in required_selection)):
                raise ExecutionOptionsError("execution_options.invalid_request")
            if any_selection:
                selected = Binding(selected_provider, selected_connection_id, selected_model,
                                   selected_variant_id, selected_harness_id)
                if connection_id is not None and selected.connection_id != connection_id:
                    raise ExecutionOptionsError("agent_setup.pairing_unavailable")
                _require_released_binding(
                    ctx, owners, selected, active=active, preset_id=setup_preset_id, purpose=purpose,
                )
        value = enumerate_execution_options(
            ctx, purpose, owners, provider=provider,
            harness_id=harness_id, selected_binding=selected, agent_public_id=agent_public_id,
            limit=limit, cursor=cursor, diagnostics=diagnostic,
            setup_preset_id=setup_preset_id, connection_id=connection_id,
            option_allowed=lambda binding, connection: allows_new_binding(
                binding, connection, enabled=active, preset_id=setup_preset_id, purpose=purpose,
            ),
        )
        result = ExecutionOptionsResponseV2.model_validate(value)
        diagnostic_status = 200
        return result
    except ExecutionOptionsError as error:
        diagnostic_status = error.status_code
        raise _option_http_error(error) from error
    except HTTPException as error:
        diagnostic_status = error.status_code
        raise
    except Exception as error:
        diagnostic_status = 503
        # Do not turn an unexpected owner failure into an empty successful
        # catalog, or render exception text containing a provider/credential.
        raise HTTPException(status_code=503, detail={
            "code": "execution_options.unavailable",
            "message": "Execution options are temporarily unavailable.", "retryable": True,
        }) from error
    finally:
        _record_execution_options_diagnostic(
            diagnostic, response, http_status=diagnostic_status, cursor_present=cursor is not None,
            preset_id=setup_preset_id, connection_filter=connection_id is not None,
        )


@router.get("/capabilities", response_model=AgentCapabilityCatalogResponse)
def get_agent_capabilities(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_local_runtime(request)
    catalog = getattr(request.app.state, "provider_catalog_service", None)
    connection_store = getattr(request.app.state, "provider_connection_store", None)
    policy_store = getattr(request.app.state, "provider_target_policy_store", None)
    readiness = getattr(request.app.state, "provider_readiness_projection", None)
    enabled = bool(getattr(request.app.state, "provider_catalog_enabled", False))
    if (
        catalog is not None
        and connection_store is not None
        and policy_store is not None
        and readiness is not None
        and enabled
    ):
        value = composed_agent_capability_catalog(
            catalog=catalog,
            organization_id=ctx.organization_id,
            connections=[
                connection for connection in connection_store.list(ctx.organization_id)
                if connection.provider_id not in {"zai", "zai-coding-plan"}
            ],
            target_policies=policy_store.list(ctx.organization_id),
            readiness=readiness,
        )
    else:
        value = public_agent_capability_catalog()
    return AgentCapabilityCatalogResponse.model_validate(value)


@router.get("", response_model=AgentDefinitionListResponse)
def list_agent_definitions(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    _require_local_runtime(request)
    _repository_root, items = _repository_agent_items(
        request,
        ctx,
        allow_unattached=True,
    )
    return AgentDefinitionListResponse(items=[_public_definition(item, ctx) for item in items])


@router.post("", response_model=AgentDefinitionResponse, status_code=status.HTTP_201_CREATED)
def create_agent_definition(
    request: Request,
    body: AgentDefinitionCreateRequest,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    require_project_write_role(request, ctx.project_membership_role)
    _require_local_runtime(request)
    preset_id = body.setup_preset_id
    if preset_id is not None and (body.instruction is None or not body.instruction.strip()):
        raise HTTPException(status_code=422, detail={
            "code": "agent_setup.instructions_required",
            "field": "instruction",
            "message": "Enter the agent’s standing instructions.",
        })
    if preset_id is not None and body.execution_option_id is None:
        raise _option_http_error(ExecutionOptionsError("execution_options.invalid_selection"))
    store = _store(request)
    repository_root = (
        _require_setup_project(request, ctx) if preset_id is not None else _project_repository_root(request, ctx)
    )
    try:
        runtime = _resolve_create_runtime(request, body, ctx)
    except HTTPException as error:
        if preset_id is not None and isinstance(error.detail, dict) and error.detail.get("code") == (
            "execution_options.selection_stale"
        ):
            logger.info("agent_setup.create_conflict", extra={
                "event": "agent_setup.create_conflict", "setup_preset_id": preset_id, "result": "selection_stale",
            })
        raise
    if preset_id == "codex" and probe_codex_account() != "authenticated":
        raise HTTPException(status_code=409, detail={
            "code": "agent_setup.codex_account_required",
            "message": "Check your Codex sign-in before creating this agent.",
        })
    tracer = _tracer()
    counter = _meter_counter(
        "pdo.agent_definition.create.count",
        "Agent definition create attempts",
    )
    dimensions = {"harness_id": runtime.harness_id}
    if preset_id is not None:
        dimensions["setup_preset_id"] = preset_id

    def _do_create():
        try:
            return store.create(
                organization_id=ctx.organization_id,
                project_id=ctx.project_id,
                name=body.name,
                label=body.label,
                description=body.description or "",
                role=body.role,
                agent_type="project-agent",
                permissions=[],
                capabilities=[],
                tools=[],
                skills=[],
                restrictions=[],
                provider=runtime.provider_id,
                connection_id=runtime.connection_id,
                connection_kind=runtime.connection_kind,
                model=runtime.model_id,
                variant_id=runtime.variant_id,
                harness_id=runtime.harness_id,
                voice_profile_public_id=body.voice_profile_public_id,
                cli_base=runtime.cli_base,
                launch_profile_id=runtime.launch_profile_id,
                transport=runtime.transport,
                instruction_text=body.instruction,
                created_by_user_id=ctx.user_id,
                lifecycle_state="published",
                repository_root=repository_root,
                organization_public_id=ctx.organization_public_id,
                project_public_id=ctx.project_public_id,
            )
        except PdoRepositoryError as exc:
            if counter is not None:
                counter.add(1, {"result": "error", **dimensions})
            if preset_id is not None:
                logger.info("agent_setup.create_conflict", extra={
                    "event": "agent_setup.create_conflict", "setup_preset_id": preset_id, "result": "repository_conflict",
                })
            raise HTTPException(
                status_code=409,
                detail={"code": exc.code, "message": exc.detail},
            ) from exc
        except ValueError as exc:
            if counter is not None:
                counter.add(1, {"result": "error", **dimensions})
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    if tracer is not None:
        with tracer.start_as_current_span("agent_definition.create") as span:
            span.set_attributes(dimensions)
            span.set_attribute("memory.backend", "local")
            span.set_attribute("repository.local", True)
            created = _do_create()
            backend = str(created.get("personal_memory_backend") or "local")
            span.set_attribute("memory.backend", backend)
            span.set_attribute("provider", str(created.get("provider") or ""))
    else:
        created = _do_create()
        backend = str(created.get("personal_memory_backend") or "local")

    if counter is not None:
        counter.add(1, {"result": "ok", "memory.backend": backend, **dimensions})
    logger.info(
        "agent_definition.created",
        extra={
            "event": "agent_definition.created",
            "memory_backend": backend,
            "provider": created.get("provider"),
            **dimensions,
        },
    )
    return _public_definition(created, ctx)


@router.post("/{public_id}/publish", response_model=AgentDefinitionResponse)
def publish_agent_definition(
    public_id: str,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    require_project_write_role(request, ctx.project_membership_role)
    _require_local_runtime(request)
    repository_root, items = _repository_agent_items(
        request,
        ctx,
        allow_unattached=True,
        reconcile=True,
    )
    if not any(item["public_id"] == public_id for item in items):
        raise HTTPException(status_code=404, detail="not found")
    assert repository_root is not None
    try:
        published = _store(request).publish(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            public_id=public_id,
            repository_root=repository_root,
            organization_public_id=ctx.organization_public_id,
            project_public_id=ctx.project_public_id,
        )
    except PdoRepositoryError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    if published is None:
        raise HTTPException(status_code=404, detail="not found")
    return _public_definition(published, ctx)


@router.patch(
    "/{agent_public_id}/runtime-binding",
    response_model=AgentRuntimeBindingUpdateResponse,
)
def update_agent_runtime_binding(
    agent_public_id: str,
    body: AgentRuntimeBindingUpdateRequest,
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    require_project_write_role(request, ctx.project_membership_role)
    _require_local_runtime(request)
    repository_root, items = _repository_agent_items(request, ctx, reconcile=False)
    current = next(
        (item for item in items if item["public_id"] == agent_public_id),
        None,
    )
    if current is None:
        raise HTTPException(status_code=404, detail="not found")

    runtime = _resolve_binding_runtime(request, body, ctx, purpose="rebind", current=current)

    original_bundle = next(
        (
            bundle
            for bundle in discover_agent_bundles(
                repository_root,
                organization_public_id=ctx.organization_public_id,
                project_public_id=ctx.project_public_id,
                repair_index=False,
            )
            if bundle.agent_id == agent_public_id
        ),
        None,
    )
    if original_bundle is None:
        raise HTTPException(status_code=404, detail="not found")
    original_manifest_bytes = agent_manifest_bytes(original_bundle)
    updated_bundle = None

    try:
        updated_bundle = update_agent_bundle_runtime_binding(
            repository_root,
            organization_public_id=ctx.organization_public_id,
            project_public_id=ctx.project_public_id,
            agent_id=agent_public_id,
            expected_manifest_sha256=body.expected_manifest_sha256,
            provider=runtime.provider_id,
            connection_id=runtime.connection_id,
            connection_kind=runtime.connection_kind,
            model=runtime.model_id,
            variant_id=runtime.variant_id,
            harness_id=runtime.harness_id,
        )
        bundles = discover_agent_bundles(
            repository_root,
            organization_public_id=ctx.organization_public_id,
            project_public_id=ctx.project_public_id,
            repair_index=False,
        )
        indexed = _store(request).reconcile_repository_agents(
            organization_id=ctx.organization_id,
            project_id=ctx.project_id,
            bundles=bundles,
            created_by_user_id=ctx.user_id,
        )
    except PdoRepositoryError as exc:
        if updated_bundle is not None:
            try:
                restore_agent_bundle_manifest(
                    repository_root,
                    organization_public_id=ctx.organization_public_id,
                    project_public_id=ctx.project_public_id,
                    agent_id=agent_public_id,
                    expected_current_sha256=agent_manifest_sha256(updated_bundle),
                    previous_manifest_bytes=original_manifest_bytes,
                )
            except PdoRepositoryError as compensation_error:
                raise HTTPException(
                    status_code=500,
                    detail={
                        "code": compensation_error.code,
                        "message": compensation_error.detail,
                    },
                ) from exc
        error_status = 404 if exc.code == "pdo_agent_not_found" else 409
        raise HTTPException(
            status_code=error_status,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    except ValueError as exc:
        if updated_bundle is not None:
            try:
                restore_agent_bundle_manifest(
                    repository_root,
                    organization_public_id=ctx.organization_public_id,
                    project_public_id=ctx.project_public_id,
                    agent_id=agent_public_id,
                    expected_current_sha256=agent_manifest_sha256(updated_bundle),
                    previous_manifest_bytes=original_manifest_bytes,
                )
            except PdoRepositoryError as compensation_error:
                raise HTTPException(
                    status_code=500,
                    detail={
                        "code": compensation_error.code,
                        "message": compensation_error.detail,
                    },
                ) from exc
        raise HTTPException(
            status_code=409,
            detail={
                "code": "pdo_agent_index_conflict",
                "message": str(exc),
            },
        ) from exc
    except SQLAlchemyError as exc:
        if updated_bundle is not None:
            try:
                restore_agent_bundle_manifest(
                    repository_root,
                    organization_public_id=ctx.organization_public_id,
                    project_public_id=ctx.project_public_id,
                    agent_id=agent_public_id,
                    expected_current_sha256=agent_manifest_sha256(updated_bundle),
                    previous_manifest_bytes=original_manifest_bytes,
                )
            except PdoRepositoryError as compensation_error:
                raise HTTPException(
                    status_code=500,
                    detail={
                        "code": compensation_error.code,
                        "message": compensation_error.detail,
                    },
                ) from exc
        raise HTTPException(
            status_code=503,
            detail={
                "code": "pdo_agent_index_unavailable",
                "message": "The agent index is temporarily unavailable.",
                "retryable": True,
            },
        ) from exc

    updated = next(
        (item for item in indexed if item["public_id"] == agent_public_id),
        None,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="not found")
    public = _public_definition(updated, ctx).model_dump()
    return AgentRuntimeBindingUpdateResponse.model_validate(
        {
            **public,
            "manifest_sha256": agent_manifest_sha256(updated_bundle),
            "effective_on_next_launch": True,
        }
    )


@router.get(
    "/runtime-binding-candidates",
    response_model=AgentRuntimeBindingCandidateListResponse,
)
def list_agent_runtime_binding_candidates(
    request: Request,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    return _eligible_runtime_binding_candidates(request, ctx)


@router.get("/runtime-bindings", response_model=list[RuntimeBindingResponse])
def list_runtime_bindings(
    request: Request,
    session_hash: str,
    ctx: ProjectContext = Depends(resolve_project_context),
):
    store = _store(request)
    chat_session_id = None
    try:
        scope = build_session_scope(
            _identity(request),
            user_id=ctx.user_id,
            organization_public_id=ctx.organization_public_id,
            project_public_id=ctx.project_public_id,
            session_hash=session_hash,
        )
        chat_session_id = scope.chat_session_id
    except SessionScopeError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    chat_session = _identity(request).get_chat_session_by_hash(
        organization_id=ctx.organization_id,
        session_hash=scope.session_hash,
    )
    if chat_session is None or str(chat_session.get("project_id") or "") != ctx.project_id:
        raise HTTPException(status_code=404, detail="not found")
    bindings = store.list_runtime_bindings(chat_session_id=chat_session_id)
    return [RuntimeBindingResponse.model_validate(item) for item in bindings]
