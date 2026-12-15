"""Single request-scoped provider and Service Role resolution authority."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import secrets
import time
from types import MappingProxyType
from typing import Literal, Mapping

from app.agent_harnesses import SERVER_OWNED_AGENT_HARNESS_IDS
from app.provider_catalog import (
    CatalogAdapterSelectionError,
    CatalogTargetDescriptor,
    ProviderCatalogService,
    select_catalog_adapter,
)
from app.provider_connections import ProviderConnection, ProviderConnectionStore
from app.provider_target_policies import CatalogTargetPolicy, ProviderTargetPolicyStore
from app.provider_verification import (
    ProviderReadiness,
    ProviderVerificationService,
    ReadinessContext,
)
from app.schemas.provider_catalog import (
    LlmAdapterDescriptor,
    ReasoningBudgetVariant,
    ReasoningEffortVariant,
    ReasoningToggleVariant,
    RuntimeAdapterDescriptor,
)
from app.schemas.provider_connections import CatalogTarget, LlmTarget
from app.service_roles import (
    ServiceRoleAssignment,
    ServiceRoleAssignmentStore,
    ServiceRoleDefinition,
    ServiceRoleRegistry,
)
from app.subscription_runtimes import SubscriptionRuntimeRegistry


Purpose = Literal[
    "agent.create",
    "agent.reconcile",
    "agent.launch",
    "agent.invoke",
    "voice.session",
    "voice.execute",
    "speech.construct",
]

_ALLOWED_AGENT_HARNESSES = frozenset((*SERVER_OWNED_AGENT_HARNESS_IDS, "codex-native"))

_ALLOWED_HARNESS_BY_PURPOSE = {
    "agent.create": _ALLOWED_AGENT_HARNESSES,
    "agent.reconcile": _ALLOWED_AGENT_HARNESSES,
    "agent.launch": _ALLOWED_AGENT_HARNESSES,
    "agent.invoke": _ALLOWED_AGENT_HARNESSES,
    "voice.session": frozenset({"provider-chat", "pipecat-stt", "pipecat-tts"}),
    "voice.execute": frozenset({"provider-chat"}),
    "speech.construct": frozenset({"pipecat-stt", "pipecat-tts"}),
}
_CATALOG_CONNECTION_KIND = {
    "api": "api_key",
    "subscription_runtime": "subscription_runtime",
    "gateway": "gateway",
    "local_runtime": "local_runtime",
}


class ProviderResolutionError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool = False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class CredentialBrokerAuthorizationToken:
    """Opaque, process-local authorization marker minted only by the resolver."""

    __slots__ = ("_digest",)

    def __init__(self, preimage: str) -> None:
        nonce = secrets.token_bytes(32)
        self._digest = sha256(nonce + preimage.encode("utf-8")).digest()

    def __repr__(self) -> str:
        return "<CredentialBrokerAuthorizationToken redacted>"

    def __copy__(self):
        raise TypeError("credential authorization tokens cannot be copied")

    def __deepcopy__(self, memo):
        del memo
        raise TypeError("credential authorization tokens cannot be copied")

    def __reduce_ex__(self, protocol):
        del protocol
        raise TypeError("credential authorization tokens cannot be serialized")


@dataclass(frozen=True, slots=True)
class ResolverContext:
    organization_id: str
    user_id: str
    purpose: Purpose
    harness_id: str
    project_id: str | None = None
    agent_public_id: str | None = None
    session_public_id: str | None = None
    expected_service_role_assignment_version: int | None = None


@dataclass(frozen=True, slots=True)
class LlmResolutionRequest:
    target: LlmTarget | None = None
    connection_public_id: str | None = None
    service_role_id: str | None = None

    def __post_init__(self) -> None:
        explicit = self.target is not None or self.connection_public_id is not None
        if explicit != (self.target is not None and self.connection_public_id is not None):
            raise ValueError("LLM target and connection must be supplied together")
        if explicit == (self.service_role_id is not None):
            raise ValueError("choose exactly one explicit LLM target or Service Role")


@dataclass(frozen=True, slots=True)
class SpeechResolutionRequest:
    target: CatalogTarget | None = None
    connection_public_id: str | None = None
    service_role_id: str | None = None

    def __post_init__(self) -> None:
        explicit = self.target is not None or self.connection_public_id is not None
        if explicit != (self.target is not None and self.connection_public_id is not None):
            raise ValueError("speech target and connection must be supplied together")
        if explicit == (self.service_role_id is not None):
            raise ValueError("choose exactly one explicit speech target or Service Role")
        if self.target is not None and self.target.capability == "llm":
            raise ValueError("speech resolution cannot select an LLM target")


@dataclass(frozen=True, slots=True, repr=False)
class ResolvedLlmExecutionPlan:
    organization_id: str
    connection_public_id: str
    connection_version: int
    target: LlmTarget
    target_fingerprint: str
    catalog_composition_revision: str
    descriptor_revision: str
    adapter_id: str
    adapter_hash: str
    runtime_revision: str
    runtime_profile_id: str | None
    endpoint_profile_id: str | None
    auth_kind: str
    readiness_verification_public_id: str
    purpose: Purpose
    harness_id: str
    credential_authorization: CredentialBrokerAuthorizationToken

    def __repr__(self) -> str:
        return (
            "<ResolvedLlmExecutionPlan "
            f"connection={self.connection_public_id!r} target={self.target_fingerprint!r} "
            "credential_authorization=redacted>"
        )


@dataclass(frozen=True, slots=True, repr=False)
class ResolvedSpeechBinding:
    organization_id: str
    connection_public_id: str
    connection_version: int
    target: CatalogTarget
    target_fingerprint: str
    catalog_composition_revision: str
    descriptor_revision: str
    adapter_id: str
    adapter_hash: str
    runtime_revision: str
    readiness_verification_public_id: str
    purpose: Purpose
    harness_id: str
    credential_authorization: CredentialBrokerAuthorizationToken

    def __repr__(self) -> str:
        return (
            "<ResolvedSpeechBinding "
            f"connection={self.connection_public_id!r} target={self.target_fingerprint!r} "
            "credential_authorization=redacted>"
        )


@dataclass(frozen=True, slots=True, repr=False)
class ResolvedServiceRoleBinding:
    role_id: str
    capability: str
    definition_revision: str
    assignment_version: int
    behavior_profile_id: str | None
    behavior_settings: Mapping[str, object]
    llm_plan: ResolvedLlmExecutionPlan | None
    speech_binding: ResolvedSpeechBinding | None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "behavior_settings",
            MappingProxyType(dict(self.behavior_settings)),
        )

    def __repr__(self) -> str:
        return (
            "<ResolvedServiceRoleBinding "
            f"role_id={self.role_id!r} assignment_version={self.assignment_version}>"
        )


def policy_revision(policy: CatalogTargetPolicy) -> str:
    return f"pdo-target-policy-v1:{policy.version}:{policy.updated_at.isoformat()}"


def _target_telemetry_attrs(target: CatalogTarget) -> dict[str, object]:
    attrs: dict[str, object] = {
        "provider.capability": target.capability,
        "provider.provider_id": target.provider_id,
    }
    for source, destination in (
        ("service_id", "provider.service_id"),
        ("model_id", "provider.model_id"),
        ("variant_id", "provider.variant_id"),
        ("voice_id", "provider.voice_id"),
    ):
        value = getattr(target, source, None)
        if value:
            attrs[destination] = str(value)
    return attrs


class ProviderConnectionResolver:
    def __init__(
        self,
        *,
        catalog: ProviderCatalogService,
        connections: ProviderConnectionStore,
        policies: ProviderTargetPolicyStore,
        verifications: ProviderVerificationService,
        service_roles: ServiceRoleRegistry,
        role_assignments: ServiceRoleAssignmentStore,
        subscription_runtimes: SubscriptionRuntimeRegistry,
        enabled: bool = True,
    ) -> None:
        self._catalog = catalog
        self._connections = connections
        self._policies = policies
        self._verifications = verifications
        self._service_roles = service_roles
        self._role_assignments = role_assignments
        self._subscription_runtimes = subscription_runtimes
        self._enabled = enabled

    def resolve_llm(
        self,
        context: ResolverContext,
        request: LlmResolutionRequest,
    ) -> ResolvedLlmExecutionPlan:
        self._validate_context(context)
        if request.service_role_id is not None:
            binding = self.resolve_service_role(context, request.service_role_id)
            if binding.llm_plan is None:
                raise ProviderResolutionError("provider.service_role_capability_mismatch")
            return binding.llm_plan
        assert request.target is not None and request.connection_public_id is not None
        resolved = self._resolve_explicit(
            context,
            request.target,
            request.connection_public_id,
            require_voice=False,
        )
        if not isinstance(resolved, ResolvedLlmExecutionPlan):
            raise ProviderResolutionError("provider.capability_mismatch")
        return resolved

    def resolve_speech(
        self,
        context: ResolverContext,
        request: SpeechResolutionRequest,
    ) -> ResolvedSpeechBinding:
        self._validate_context(context)
        if request.service_role_id is not None:
            binding = self.resolve_service_role(context, request.service_role_id)
            if binding.speech_binding is None:
                raise ProviderResolutionError("provider.service_role_capability_mismatch")
            return binding.speech_binding
        assert request.target is not None and request.connection_public_id is not None
        resolved = self._resolve_explicit(
            context,
            request.target,
            request.connection_public_id,
            require_voice=True,
        )
        if not isinstance(resolved, ResolvedSpeechBinding):
            raise ProviderResolutionError("provider.capability_mismatch")
        return resolved

    def resolve_service_role(
        self,
        context: ResolverContext,
        role_id: str,
    ) -> ResolvedServiceRoleBinding:
        from app.provider_observability import (
            add_provider_counter,
            provider_span,
            set_provider_span_result,
        )

        span_attrs = {
            "provider.role_id": role_id,
            "provider.purpose": context.purpose,
            "provider.harness_id": context.harness_id,
        }
        with provider_span("provider.service_role.resolve", span_attrs) as span:
            try:
                binding = self._resolve_service_role_unobserved(context, role_id)
            except ProviderResolutionError as error:
                metric_attrs = {
                    "provider.role_id": role_id,
                    "provider.result": "rejected",
                    "provider.reason_code": error.code,
                }
                set_provider_span_result(
                    span,
                    result="rejected",
                    reason_code=error.code,
                )
                add_provider_counter(
                    "pdo.provider.service_role.resolution.total",
                    attrs=metric_attrs,
                )
                raise
            except BaseException:
                reason_code = "provider.service_role_resolution_failed"
                metric_attrs = {
                    "provider.role_id": role_id,
                    "provider.result": "failed",
                    "provider.reason_code": reason_code,
                }
                set_provider_span_result(span, result="failed", reason_code=reason_code)
                add_provider_counter(
                    "pdo.provider.service_role.resolution.total",
                    attrs=metric_attrs,
                )
                raise
            set_provider_span_result(span, result="ok")
            add_provider_counter(
                "pdo.provider.service_role.resolution.total",
                attrs={
                    "provider.capability": binding.capability,
                    "provider.role_id": role_id,
                    "provider.result": "ok",
                },
            )
            return binding

    def _resolve_service_role_unobserved(
        self,
        context: ResolverContext,
        role_id: str,
    ) -> ResolvedServiceRoleBinding:
        self._validate_context(context)
        try:
            definition = self._service_roles.get(role_id)
        except LookupError as error:
            raise ProviderResolutionError("provider.service_role_unknown") from error
        assignment = self._role_assignments.get(context.organization_id, role_id)
        if assignment is None:
            raise ProviderResolutionError("provider.service_role_unassigned")
        self._validate_assignment(context, definition, assignment)
        current_policy = self._policies.get(
            context.organization_id,
            assignment.target_fingerprint,
        )
        if current_policy is None or current_policy.version != assignment.policy_version:
            raise ProviderResolutionError("provider.service_role_assignment_stale")
        resolved = self._resolve_explicit(
            context,
            assignment.target,
            assignment.connection_public_id,
            require_voice=definition.required_readiness == "voice_verified",
        )
        if (
            resolved.connection_version != assignment.connection_version
            or resolved.catalog_composition_revision != assignment.catalog_composition_revision
            or resolved.descriptor_revision != assignment.descriptor_revision
            or resolved.readiness_verification_public_id != assignment.source_verification_public_id
        ):
            raise ProviderResolutionError("provider.service_role_assignment_stale")
        return ResolvedServiceRoleBinding(
            role_id=role_id,
            capability=definition.capability,
            definition_revision=definition.definition_revision,
            assignment_version=assignment.version,
            behavior_profile_id=definition.behavior_profile_id,
            behavior_settings=assignment.settings,
            llm_plan=(resolved if isinstance(resolved, ResolvedLlmExecutionPlan) else None),
            speech_binding=(resolved if isinstance(resolved, ResolvedSpeechBinding) else None),
        )

    def _resolve_explicit(
        self,
        context: ResolverContext,
        target: CatalogTarget,
        connection_public_id: str,
        *,
        require_voice: bool,
    ) -> ResolvedLlmExecutionPlan | ResolvedSpeechBinding:
        from app.provider_observability import (
            add_provider_counter,
            provider_span,
            record_provider_histogram,
            set_provider_span_result,
        )

        started = time.perf_counter()
        target_attrs = _target_telemetry_attrs(target)
        span_attrs = {
            **target_attrs,
            "provider.purpose": context.purpose,
            "provider.harness_id": context.harness_id,
        }
        metric_base = {
            "provider.capability": target.capability,
            "provider.provider_id": target.provider_id,
        }
        service_id = getattr(target, "service_id", None)
        if service_id:
            metric_base["provider.service_id"] = str(service_id)
        with provider_span("provider.connection.resolve", span_attrs) as span:
            try:
                resolved = self._resolve_explicit_unobserved(
                    context,
                    target,
                    connection_public_id,
                    require_voice=require_voice,
                )
            except ProviderResolutionError as error:
                metric_attrs = {
                    **metric_base,
                    "provider.result": "rejected",
                    "provider.reason_code": error.code,
                }
                set_provider_span_result(
                    span,
                    result="rejected",
                    reason_code=error.code,
                )
                add_provider_counter("pdo.provider.resolution.total", attrs=metric_attrs)
                record_provider_histogram(
                    "pdo.provider.resolution.duration_ms",
                    (time.perf_counter() - started) * 1000,
                    metric_attrs,
                )
                raise
            except BaseException:
                reason_code = "provider.resolution_failed"
                metric_attrs = {
                    **metric_base,
                    "provider.result": "failed",
                    "provider.reason_code": reason_code,
                }
                set_provider_span_result(span, result="failed", reason_code=reason_code)
                add_provider_counter("pdo.provider.resolution.total", attrs=metric_attrs)
                record_provider_histogram(
                    "pdo.provider.resolution.duration_ms",
                    (time.perf_counter() - started) * 1000,
                    metric_attrs,
                )
                raise
            metric_attrs = {**metric_base, "provider.result": "ok"}
            set_provider_span_result(span, result="ok")
            add_provider_counter("pdo.provider.resolution.total", attrs=metric_attrs)
            record_provider_histogram(
                "pdo.provider.resolution.duration_ms",
                (time.perf_counter() - started) * 1000,
                metric_attrs,
            )
            return resolved

    def _resolve_explicit_unobserved(
        self,
        context: ResolverContext,
        target: CatalogTarget,
        connection_public_id: str,
        *,
        require_voice: bool,
    ) -> ResolvedLlmExecutionPlan | ResolvedSpeechBinding:
        try:
            descriptor = self._catalog.get_target(target)
        except LookupError as error:
            raise ProviderResolutionError("provider.target_not_cataloged") from error
        if not descriptor.packaged or not descriptor.adapters:
            raise ProviderResolutionError("provider.target_not_packaged")
        connection = self._connections.get(context.organization_id, connection_public_id)
        if connection is None:
            raise ProviderResolutionError("provider.connection_not_found")
        try:
            adapter = select_catalog_adapter(
                descriptor,
                connection_kind=connection.connection_kind,
                auth_method_id=connection.auth_method_id,
                endpoint_profile_id=connection.endpoint_profile_id,
                runtime_profile_id=connection.runtime_profile_id,
            )
        except CatalogAdapterSelectionError as error:
            raise ProviderResolutionError(error.code) from error
        self._validate_connection(connection, descriptor, adapter)
        policy = self._policies.get(context.organization_id, descriptor.target_fingerprint)
        if policy is None or not policy.enabled:
            raise ProviderResolutionError("provider.target_disabled")
        if (
            policy.composition_revision != self._catalog.composition_revision()
            or policy.component_revision != descriptor.component_revision
        ):
            raise ProviderResolutionError("provider.target_policy_stale")
        readiness_context = self._readiness_context(
            connection,
            policy,
            descriptor,
            adapter,
        )
        readiness = self._verifications.current(readiness_context)
        verification_id = self._required_verification(readiness, require_voice=require_voice)
        token = CredentialBrokerAuthorizationToken(
            ":".join(
                (
                    connection.organization_id,
                    connection.public_id,
                    str(connection.version),
                    descriptor.target_fingerprint,
                    adapter.adapter_id,
                    context.purpose,
                    context.harness_id,
                )
            )
        )
        common = {
            "organization_id": connection.organization_id,
            "connection_public_id": connection.public_id,
            "connection_version": connection.version,
            "target": target,
            "target_fingerprint": descriptor.target_fingerprint,
            "catalog_composition_revision": self._catalog.composition_revision(),
            "descriptor_revision": descriptor.component_revision,
            "adapter_id": adapter.adapter_id,
            "adapter_hash": adapter.runtime_artifact_sha256,
            "runtime_revision": adapter.runtime_revision,
            "readiness_verification_public_id": verification_id,
            "purpose": context.purpose,
            "harness_id": context.harness_id,
            "credential_authorization": token,
        }
        if isinstance(target, LlmTarget):
            return ResolvedLlmExecutionPlan(
                **common,  # type: ignore[arg-type]
                runtime_profile_id=connection.runtime_profile_id,
                endpoint_profile_id=connection.endpoint_profile_id,
                auth_kind=connection.connection_kind,
            )
        return ResolvedSpeechBinding(**common)  # type: ignore[arg-type]

    def _validate_context(self, context: ResolverContext) -> None:
        if not self._enabled:
            raise ProviderResolutionError("provider.catalog_disabled")
        allowed = _ALLOWED_HARNESS_BY_PURPOSE.get(context.purpose)
        if allowed is None or context.harness_id not in allowed:
            raise ProviderResolutionError("provider.harness_not_allowed")
        if context.purpose.startswith("agent.") and context.project_id is None:
            raise ProviderResolutionError("provider.project_context_required")
        if context.purpose in {"agent.launch", "agent.invoke", "voice.execute"}:
            if context.agent_public_id is None or context.session_public_id is None:
                raise ProviderResolutionError("provider.agent_session_context_required")

    def _validate_connection(
        self,
        connection: ProviderConnection,
        descriptor: CatalogTargetDescriptor,
        adapter: RuntimeAdapterDescriptor,
    ) -> None:
        if connection.provider_id != descriptor.target.provider_id:
            raise ProviderResolutionError("provider.connection_target_mismatch")
        if descriptor.target.capability not in connection.capabilities:
            raise ProviderResolutionError("provider.connection_capability_mismatch")
        if not connection.enabled or connection.status != "connected":
            raise ProviderResolutionError("provider.connection_not_connected", retryable=True)
        catalog_kind = _CATALOG_CONNECTION_KIND.get(connection.connection_kind)
        if catalog_kind not in adapter.connection_kinds:
            raise ProviderResolutionError("provider.connection_kind_incompatible")
        if connection.auth_method_id not in adapter.auth_method_ids:
            raise ProviderResolutionError("provider.auth_method_incompatible")
        if isinstance(adapter, LlmAdapterDescriptor):
            if connection.connection_kind in {"api", "gateway"}:
                if not connection.secret_present:
                    raise ProviderResolutionError("provider.credential_missing")
                if connection.endpoint_profile_id not in adapter.endpoint_profile_ids:
                    raise ProviderResolutionError("provider.endpoint_profile_incompatible")
            else:
                if connection.runtime_profile_id is None:
                    raise ProviderResolutionError("provider.runtime_profile_missing")
                try:
                    availability = self._subscription_runtimes.availability(
                        connection.runtime_profile_id
                    )
                except LookupError as error:
                    raise ProviderResolutionError(
                        "provider.subscription_runtime_unavailable"
                    ) from error
                profile = availability.profile
                if (
                    profile.provider_id != connection.provider_id
                    or profile.auth_method_id != connection.auth_method_id
                    or profile.adapter_id != adapter.adapter_id
                    or profile.runtime_revision != adapter.runtime_revision
                    or profile.protocol != adapter.protocol_version
                    or profile.runtime_profile_id not in adapter.runtime_profile_ids
                    or not isinstance(descriptor.target, LlmTarget)
                    or profile.model_id != descriptor.target.model_id
                    or profile.streaming != adapter.streaming
                    or profile.cancellation != adapter.cancellation
                    or profile.session_affinity != adapter.session_affinity
                ):
                    raise ProviderResolutionError("provider.subscription_runtime_incompatible")
                if not availability.available:
                    raise ProviderResolutionError(availability.reason_code, retryable=True)
            if isinstance(descriptor.target, LlmTarget):
                model = self._catalog.get_llm_model(
                    descriptor.target.provider_id,
                    descriptor.target.model_id,
                )
                variant = next(
                    (
                        item
                        for item in model.variants
                        if item.variant_id == descriptor.target.variant_id
                    ),
                    None,
                )
                if isinstance(variant, ReasoningEffortVariant):
                    variant_kind = "reasoning_effort"
                elif isinstance(variant, ReasoningToggleVariant):
                    variant_kind = "reasoning_toggle"
                elif isinstance(variant, ReasoningBudgetVariant):
                    variant_kind = "reasoning_budget"
                else:
                    variant_kind = None
                if variant_kind is not None and variant_kind not in adapter.variant_kinds:
                    raise ProviderResolutionError("provider.variant_incompatible")

    def _readiness_context(
        self,
        connection: ProviderConnection,
        policy: CatalogTargetPolicy,
        descriptor: CatalogTargetDescriptor,
        adapter: RuntimeAdapterDescriptor,
    ) -> ReadinessContext:
        return ReadinessContext(
            organization_id=connection.organization_id,
            connection_public_id=connection.public_id,
            connection_version=connection.version,
            capability=descriptor.target.capability,
            target=descriptor.target,
            cataloged=True,
            packaged=True,
            connected=connection.enabled and connection.status == "connected",
            target_enabled=policy.enabled,
            catalog_composition_revision=self._catalog.composition_revision(),
            descriptor_revision=descriptor.component_revision,
            adapter_id=adapter.adapter_id,
            adapter_hash=adapter.runtime_artifact_sha256,
            runtime_revision=adapter.runtime_revision,
            policy_revision=policy_revision(policy),
        )

    @staticmethod
    def _required_verification(
        readiness: ProviderReadiness,
        *,
        require_voice: bool,
    ) -> str:
        if require_voice:
            if not readiness.voice_verified or readiness.voice_verification_public_id is None:
                raise ProviderResolutionError(
                    "provider.voice_verification_required",
                    retryable=True,
                )
            return readiness.voice_verification_public_id
        if not readiness.runtime_verified or readiness.runtime_verification_public_id is None:
            raise ProviderResolutionError(
                "provider.runtime_verification_required",
                retryable=True,
            )
        return readiness.runtime_verification_public_id

    @staticmethod
    def _validate_assignment(
        context: ResolverContext,
        definition: ServiceRoleDefinition,
        assignment: ServiceRoleAssignment,
    ) -> None:
        if assignment.organization_id != context.organization_id:
            raise ProviderResolutionError("provider.service_role_unassigned")
        if assignment.definition_revision != definition.definition_revision:
            raise ProviderResolutionError("provider.service_role_definition_stale")
        if assignment.target.capability != definition.capability:
            raise ProviderResolutionError("provider.service_role_capability_mismatch")
        if (
            context.expected_service_role_assignment_version is not None
            and assignment.version != context.expected_service_role_assignment_version
        ):
            raise ProviderResolutionError("provider.service_role_session_stale")


def resolve_persisted_agent_llm(
    resolver: ProviderConnectionResolver,
    *,
    organization_id: str,
    user_id: str,
    project_id: str,
    manifest: Mapping[str, object],
    purpose: Literal["agent.reconcile", "agent.launch", "agent.invoke"],
    session_public_id: str | None = None,
) -> ResolvedLlmExecutionPlan | None:
    """Re-derive one portable agent manifest's canonical LLM binding.

    Legacy native harnesses remain under their finite compatibility resolver.
    Provider-backed agents never carry readiness claims in the repository;
    every reconcile, launch, and invocation resolves current organization,
    catalog, connection, policy, adapter, and evidence revisions again.
    """

    harness_id = str(manifest.get("harness_id") or "").strip().casefold()
    if harness_id not in SERVER_OWNED_AGENT_HARNESS_IDS:
        return None
    agent_public_id = str(manifest.get("agent_id") or "").strip()
    if not agent_public_id:
        raise ProviderResolutionError("provider.agent_manifest_invalid")
    try:
        target = LlmTarget(
            capability="llm",
            provider_id=str(manifest.get("provider") or ""),
            model_id=str(manifest.get("model") or ""),
            variant_id=(str(manifest.get("variant_id") or "").strip() or None),
        )
    except ValueError as error:
        raise ProviderResolutionError("provider.agent_manifest_invalid") from error
    return resolver.resolve_llm(
        ResolverContext(
            organization_id=organization_id,
            user_id=user_id,
            project_id=project_id,
            agent_public_id=agent_public_id,
            session_public_id=session_public_id,
            purpose=purpose,
            harness_id=harness_id,
        ),
        LlmResolutionRequest(
            target=target,
            connection_public_id=str(manifest.get("connection_id") or ""),
        ),
    )
