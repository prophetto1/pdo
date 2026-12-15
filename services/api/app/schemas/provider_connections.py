"""Closed provider-connection, target, and Service Role contracts.

These models contain only safe references and operator-editable metadata. Secret
values are accepted solely by ``ProviderCredentialReplace`` and must never be
serialized back through a response model.
"""

from __future__ import annotations

from hashlib import sha256
import json
from typing import Annotated, Any, Generic, Literal, TypeAlias, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.schemas.provider_catalog import (
    CredentialSchemaDescriptor,
    LlmModelDescriptor,
    ModelId,
    ProviderDescriptor,
    Revision,
    RuntimeAdapterDescriptor,
    StableId,
)


Capability: TypeAlias = Literal["llm", "stt", "tts"]
ConnectionKind: TypeAlias = Literal["api", "subscription_runtime", "gateway", "local_runtime"]
ConnectionStatus: TypeAlias = Literal[
    "needs_migration", "disconnected", "connected", "revoked", "disabled", "error"
]


class StrictContract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class LlmTarget(StrictContract):
    capability: Literal["llm"]
    provider_id: StableId
    model_id: ModelId
    variant_id: StableId | None = None


class SttTarget(StrictContract):
    capability: Literal["stt"]
    provider_id: StableId
    service_id: StableId
    model_id: ModelId


class TtsTarget(StrictContract):
    capability: Literal["tts"]
    provider_id: StableId
    service_id: StableId
    model_id: ModelId
    voice_id: StableId
    settings_revision: Revision


CatalogTarget: TypeAlias = Annotated[
    LlmTarget | SttTarget | TtsTarget,
    Field(discriminator="capability"),
]


class ProviderApiError(StrictContract):
    code: StableId
    message: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    retryable: bool
    current_version: int | None = None


class ProviderConnectionSummary(StrictContract):
    public_id: Annotated[str, StringConstraints(pattern=r"^pc_[a-f0-9]{32}$")]
    organization_id: str
    label: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    provider_id: StableId
    connection_kind: ConnectionKind
    auth_method_id: StableId
    capabilities: list[Capability]
    endpoint_profile_id: StableId | None = None
    runtime_profile_id: StableId | None = None
    enabled: bool
    status: ConnectionStatus
    last_error_code: StableId | None = None
    credential_expires_at: str | None = None
    version: Annotated[int, Field(gt=0)]
    secret_present: bool


class ProviderConnectionVerificationSummary(StrictContract):
    runtime_passed: bool
    voice_passed: bool
    evidence_count: Annotated[int, Field(ge=0)]


class ProviderConnectionDetail(ProviderConnectionSummary):
    credential_schema: CredentialSchemaDescriptor | None = None
    verification_summary: ProviderConnectionVerificationSummary


class ProviderConnectionPage(StrictContract):
    items: list[ProviderConnectionDetail]
    next_cursor: str | None = None


class ProviderAvailability(StrictContract):
    configured: bool
    connected: bool
    connection_count: Annotated[int, Field(ge=0)]
    reason_codes: list[StableId]


class ProviderSummaryView(ProviderDescriptor):
    availability: ProviderAvailability


class CatalogTargetPolicySummary(StrictContract):
    enabled: bool
    version: Annotated[int, Field(gt=0)]
    composition_revision: Revision
    component_revision: Revision


class CatalogReadinessSummary(StrictContract):
    runtime_verified: bool
    voice_verified: bool
    reason_codes: list[StableId]


class CatalogTargetSummary(StrictContract):
    target: CatalogTarget
    target_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    descriptor: dict[str, Any]
    descriptor_revision: Revision
    cataloged: Literal[True]
    packaged: bool
    adapters: list[RuntimeAdapterDescriptor]
    policy: CatalogTargetPolicySummary | None = None
    connections: list[ProviderConnectionSummary]
    readiness: CatalogReadinessSummary


PageItem = TypeVar("PageItem")


class CatalogPageResponse(StrictContract, Generic[PageItem]):
    items: list[PageItem]
    next_cursor: str | None = None
    composition_revision: Revision
    component_revisions: dict[str, Revision | None]


class LlmModelDetailView(LlmModelDescriptor):
    composition_revision: Revision


class ProviderActionAccepted(StrictContract):
    action_public_id: StableId
    action_version: Annotated[int, Field(gt=0)]
    connection_public_id: StableId
    accepted_connection_version: Annotated[int, Field(gt=0)]
    status: Literal["accepted", "running", "awaiting_user", "succeeded", "failed", "cancelled"]
    event_path: str


class ProviderVerificationView(StrictContract):
    public_id: StableId
    organization_id: str
    connection_public_id: StableId
    connection_version: Annotated[int, Field(gt=0)]
    capability: Capability
    target_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    catalog_composition_revision: Revision
    descriptor_revision: Revision
    adapter_id: StableId
    adapter_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    runtime_revision: Revision
    policy_revision: Revision
    verification_kind: Literal["runtime", "voice"]
    prerequisites: dict[str, bool]
    metrics: dict[str, int | float | bool]
    passed: bool
    safe_error_code: StableId | None = None
    verifier_version: Revision
    actor_user_id: str
    created_at: str


class ProviderVerificationPage(StrictContract):
    items: list[ProviderVerificationView]
    next_cursor: str | None = None


class CatalogTargetPolicyView(StrictContract):
    organization_id: str
    target: CatalogTarget
    target_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    capability: Capability
    enabled: bool
    composition_revision: Revision
    component_revision: Revision
    version: Annotated[int, Field(gt=0)]
    created_by_user_id: str
    updated_by_user_id: str
    created_at: str
    updated_at: str


class ServiceRoleDefinitionView(StrictContract):
    role_id: StableId
    display_name: str
    purpose: str
    consumers: list[str]
    capability: Capability
    required_readiness: Literal["runtime_verified", "voice_verified"]
    behavior_profile_id: StableId | None = None
    settings_schema: dict[str, Any]
    definition_revision: Revision


class ServiceRoleAssignmentView(StrictContract):
    organization_id: str
    role_id: StableId
    connection_public_id: StableId
    connection_version: Annotated[int, Field(gt=0)]
    target: CatalogTarget
    target_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    settings: dict[str, Any]
    definition_revision: Revision
    catalog_composition_revision: Revision
    descriptor_revision: Revision
    policy_version: Annotated[int, Field(gt=0)]
    source_verification_public_id: StableId
    version: Annotated[int, Field(gt=0)]
    normalized_manifest: dict[str, Any]
    created_at: str
    updated_at: str


class ServiceRoleResolutionView(StrictContract):
    eligible: bool
    reason_codes: list[StableId]
    retryable: bool | None = None
    definition_revision: Revision | None = None
    assignment_version: int | None = None


class ServiceRoleItemView(StrictContract):
    definition: ServiceRoleDefinitionView
    assignment: ServiceRoleAssignmentView | None = None
    resolution: ServiceRoleResolutionView


class ServiceRolePage(StrictContract):
    items: list[ServiceRoleItemView]


def canonical_target_json(target: CatalogTarget) -> str:
    return json.dumps(
        target.model_dump(mode="json", exclude_none=True),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def target_fingerprint(target: CatalogTarget) -> str:
    return sha256(canonical_target_json(target).encode("utf-8")).hexdigest()


class ProviderConnectionCreate(StrictContract):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    provider_id: StableId
    connection_kind: ConnectionKind
    auth_method_id: StableId
    capabilities: list[Capability] = Field(min_length=1)
    endpoint_profile_id: StableId | None = None
    runtime_profile_id: StableId | None = None
    enabled: bool = False

    @model_validator(mode="after")
    def valid_connection_shape(self) -> ProviderConnectionCreate:
        if len(set(self.capabilities)) != len(self.capabilities):
            raise ValueError("duplicate provider connection capability")
        if self.connection_kind in {"subscription_runtime", "local_runtime"}:
            if self.runtime_profile_id is None:
                raise ValueError("runtime connection requires runtime_profile_id")
            if self.endpoint_profile_id is not None:
                raise ValueError("runtime connection cannot select endpoint_profile_id")
        elif self.runtime_profile_id is not None:
            raise ValueError("API and gateway connections cannot select runtime_profile_id")
        return self


class ProviderConnectionPatch(StrictContract):
    label: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=120),
        ]
        | None
    ) = None
    capabilities: list[Capability] | None = None
    endpoint_profile_id: StableId | None = None
    runtime_profile_id: StableId | None = None
    enabled: bool | None = None
    expected_version: Annotated[int, Field(gt=0)]

    @model_validator(mode="after")
    def unique_capabilities(self) -> ProviderConnectionPatch:
        if self.capabilities is not None:
            if not self.capabilities:
                raise ValueError("at least one provider connection capability is required")
            if len(set(self.capabilities)) != len(self.capabilities):
                raise ValueError("duplicate provider connection capability")
        return self


class ProviderCredentialReplace(StrictContract):
    credential_schema_id: StableId
    credential_schema_version: Annotated[int, Field(gt=0)]
    fields: dict[StableId, Annotated[str, StringConstraints(max_length=8192)]] = Field(
        min_length=1,
        max_length=32,
    )
    expected_version: Annotated[int, Field(gt=0)]


class CatalogTargetPolicyUpdate(StrictContract):
    target: CatalogTarget
    enabled: bool
    expected_version: Annotated[int, Field(ge=0)]


class ServiceRoleAssignmentUpdate(StrictContract):
    connection_public_id: Annotated[str, StringConstraints(pattern=r"^pc_[a-f0-9]{32}$")]
    target: CatalogTarget
    settings: dict[str, Any]
    expected_version: Annotated[int, Field(ge=0)]


class ProviderConnectionActionCreate(StrictContract):
    action: Literal["login", "logout", "verify"]
    expected_version: Annotated[int, Field(gt=0)]
    capability: Capability | None = None
    target: CatalogTarget | None = None
    verification_kind: Literal["runtime", "voice"] | None = None

    @model_validator(mode="after")
    def valid_action_shape(self) -> ProviderConnectionActionCreate:
        verification_fields = (self.capability, self.target, self.verification_kind)
        if self.action == "verify":
            if any(value is None for value in verification_fields):
                raise ValueError("verify requires capability, target, and verification_kind")
            if self.target is not None and self.target.capability != self.capability:
                raise ValueError("verify target capability does not match capability")
        elif any(value is not None for value in verification_fields):
            raise ValueError("login and logout cannot select verification fields")
        return self


class ProviderConnectionActionCancel(StrictContract):
    expected_version: Annotated[int, Field(gt=0)]
    reason_code: StableId


class ProviderErrorEnvelope(StrictContract):
    code: StableId
    message: Annotated[str, StringConstraints(min_length=1, max_length=240)]
    retryable: bool
    current_version: Annotated[int, Field(gt=0)] | None = None
