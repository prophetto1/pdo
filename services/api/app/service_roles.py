"""Finite PDO Service Role registry and organization assignment authority."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
import threading
from types import MappingProxyType
from typing import Callable, Literal, Mapping, Protocol

from app.provider_target_policies import CatalogTargetPolicy
from app.provider_verification import ProviderReadiness
from app.schemas.provider_connections import (
    CatalogTarget,
    LlmTarget,
    ServiceRoleAssignmentUpdate,
    SttTarget,
    TtsTarget,
    canonical_target_json,
    target_fingerprint,
)


class UnknownServiceRoleError(LookupError):
    pass


class RoleEligibilityError(ValueError):
    pass


class ServiceRoleVersionError(RuntimeError):
    def __init__(self, current_version: int | None):
        super().__init__("service role assignment version is stale")
        self.current_version = current_version


def _now() -> datetime:
    return datetime.now(UTC)


def _revision(value: Mapping[str, object]) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"pdo-service-role-v1:{sha256(payload).hexdigest()}"


def _freeze_value(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze_value(item) for key, item in value.items()})
    if isinstance(value, list | tuple):
        return tuple(_freeze_value(item) for item in value)
    return value


def _freeze_mapping(value: Mapping[str, object]) -> Mapping[str, object]:
    frozen = _freeze_value(value)
    assert isinstance(frozen, Mapping)
    return frozen


@dataclass(frozen=True, slots=True)
class ServiceRoleDefinition:
    role_id: str
    display_name: str
    purpose: str
    consumers: tuple[str, ...]
    capability: Literal["llm", "stt", "tts"]
    required_readiness: Literal["runtime_verified", "voice_verified"]
    behavior_profile_id: str | None
    settings_schema: Mapping[str, object]
    definition_revision: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "consumers", tuple(self.consumers))
        object.__setattr__(self, "settings_schema", _freeze_mapping(self.settings_schema))


def _definition(
    *,
    role_id: str,
    display_name: str,
    purpose: str,
    consumers: tuple[str, ...],
    capability: Literal["llm", "stt", "tts"],
    required_readiness: Literal["runtime_verified", "voice_verified"],
    behavior_profile_id: str | None,
    settings_schema: Mapping[str, object],
) -> ServiceRoleDefinition:
    base = {
        "role_id": role_id,
        "display_name": display_name,
        "purpose": purpose,
        "consumers": list(consumers),
        "capability": capability,
        "required_readiness": required_readiness,
        "behavior_profile_id": behavior_profile_id,
        "settings_schema": settings_schema,
    }
    return ServiceRoleDefinition(
        role_id=role_id,
        display_name=display_name,
        purpose=purpose,
        consumers=consumers,
        capability=capability,
        required_readiness=required_readiness,
        behavior_profile_id=behavior_profile_id,
        settings_schema=settings_schema,
        definition_revision=_revision(base),
    )


_EMPTY_SETTINGS = {"type": "object", "additionalProperties": False, "properties": {}}
_ROLE_DEFINITIONS = (
    _definition(
        role_id="voice.response",
        display_name="Voice response",
        purpose="Produce a low-latency conversational response for a live voice session.",
        consumers=("PdoAgentExecutionFacade", "PdoAgentBridge"),
        capability="llm",
        required_readiness="voice_verified",
        behavior_profile_id="voice.concise-conversational.v1",
        settings_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "max_output_tokens": {
                    "type": "integer",
                    "minimum": 64,
                    "maximum": 2048,
                    "default": 512,
                }
            },
        },
    ),
    _definition(
        role_id="voice.synthesis",
        display_name="Voice synthesis",
        purpose="Stream interruptible speech for a live voice response.",
        consumers=("PipecatTtsFactory",),
        capability="tts",
        required_readiness="voice_verified",
        behavior_profile_id=None,
        settings_schema=_EMPTY_SETTINGS,
    ),
    _definition(
        role_id="voice.transcription",
        display_name="Voice transcription",
        purpose="Stream interim and final transcription for a live voice session.",
        consumers=("PipecatSttFactory",),
        capability="stt",
        required_readiness="voice_verified",
        behavior_profile_id=None,
        settings_schema=_EMPTY_SETTINGS,
    ),
)


class ServiceRoleRegistry:
    def __init__(self) -> None:
        self._definitions = {definition.role_id: definition for definition in _ROLE_DEFINITIONS}

    def list(self) -> tuple[ServiceRoleDefinition, ...]:
        return tuple(self._definitions[key] for key in sorted(self._definitions))

    def get(self, role_id: str) -> ServiceRoleDefinition:
        try:
            return self._definitions[role_id]
        except KeyError as error:
            raise UnknownServiceRoleError("service role is unavailable") from error


@dataclass(frozen=True, slots=True)
class ConnectionEligibility:
    organization_id: str
    public_id: str
    provider_id: str
    capabilities: frozenset[str]
    enabled: bool
    status: str
    version: int


@dataclass(frozen=True, slots=True)
class RoleTargetFacts:
    target: CatalogTarget
    streaming: bool
    cancellation: bool
    session_affinity: bool
    interruption: bool
    interim_results: bool
    final_results: bool
    reasoning_behavior: str | None
    structured_output_required: bool
    descriptor_revision: str
    adapter_id: str
    adapter_hash: str


@dataclass(frozen=True, slots=True)
class ServiceRoleAssignment:
    organization_id: str
    role_id: str
    connection_public_id: str
    connection_version: int
    target: CatalogTarget
    target_fingerprint: str
    settings: Mapping[str, object]
    definition_revision: str
    catalog_composition_revision: str
    descriptor_revision: str
    policy_version: int
    source_verification_public_id: str
    version: int
    created_by_user_id: str
    updated_by_user_id: str
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "settings", _freeze_mapping(self.settings))

    @property
    def normalized_manifest(self) -> Mapping[str, object]:
        return {
            "schema_version": "pdo.service-role-assignment.v1",
            "role_id": self.role_id,
            "definition_revision": self.definition_revision,
            "connection_public_id": self.connection_public_id,
            "connection_version": self.connection_version,
            "target": json.loads(canonical_target_json(self.target)),
            "target_fingerprint": self.target_fingerprint,
            "settings": dict(self.settings),
            "catalog_composition_revision": self.catalog_composition_revision,
            "descriptor_revision": self.descriptor_revision,
            "policy_version": self.policy_version,
            "source_verification_public_id": self.source_verification_public_id,
            "assignment_version": self.version,
        }


@dataclass(frozen=True, slots=True)
class ServiceRoleView:
    definition: ServiceRoleDefinition
    assignment: ServiceRoleAssignment | None


class ServiceRoleAssignmentStore(Protocol):
    def get(self, organization_id: str, role_id: str) -> ServiceRoleAssignment | None: ...

    def list(self, organization_id: str) -> tuple[ServiceRoleAssignment, ...]: ...

    def compare_and_set(
        self,
        assignment: ServiceRoleAssignment,
        *,
        expected_version: int,
    ) -> ServiceRoleAssignment: ...

    def delete(self, organization_id: str, role_id: str, *, expected_version: int) -> None: ...


class InMemoryServiceRoleAssignmentStore:
    """Deterministic fixture store. Production uses SQLAlchemy."""

    def __init__(self) -> None:
        self._assignments: dict[tuple[str, str], ServiceRoleAssignment] = {}
        self._lock = threading.RLock()

    def get(self, organization_id: str, role_id: str) -> ServiceRoleAssignment | None:
        with self._lock:
            return self._assignments.get((organization_id, role_id))

    def list(self, organization_id: str) -> tuple[ServiceRoleAssignment, ...]:
        with self._lock:
            return tuple(
                sorted(
                    (
                        assignment
                        for (assignment_org, _), assignment in self._assignments.items()
                        if assignment_org == organization_id
                    ),
                    key=lambda assignment: assignment.role_id,
                )
            )

    def compare_and_set(
        self,
        assignment: ServiceRoleAssignment,
        *,
        expected_version: int,
    ) -> ServiceRoleAssignment:
        key = (assignment.organization_id, assignment.role_id)
        with self._lock:
            current = self._assignments.get(key)
            current_version = current.version if current is not None else 0
            if current_version != expected_version:
                raise ServiceRoleVersionError(current.version if current is not None else None)
            self._assignments[key] = assignment
            return assignment

    def delete(self, organization_id: str, role_id: str, *, expected_version: int) -> None:
        key = (organization_id, role_id)
        with self._lock:
            current = self._assignments.get(key)
            if current is None or current.version != expected_version:
                raise ServiceRoleVersionError(current.version if current is not None else None)
            del self._assignments[key]


class ServiceRoleAssignmentService:
    def __init__(
        self,
        registry: ServiceRoleRegistry,
        store: ServiceRoleAssignmentStore,
        *,
        load_connection: Callable[[str, str], ConnectionEligibility | None],
        load_policy: Callable[[str, CatalogTarget], CatalogTargetPolicy | None],
        load_readiness: Callable[[ConnectionEligibility, CatalogTarget], ProviderReadiness],
        lookup_target_facts: Callable[[CatalogTarget], RoleTargetFacts | None],
    ) -> None:
        self._registry = registry
        self._store = store
        self._load_connection = load_connection
        self._load_policy = load_policy
        self._load_readiness = load_readiness
        self._lookup_target_facts = lookup_target_facts

    def list(self, *, organization_id: str) -> tuple[ServiceRoleView, ...]:
        assignments = {
            assignment.role_id: assignment for assignment in self._store.list(organization_id)
        }
        return tuple(
            ServiceRoleView(definition, assignments.get(definition.role_id))
            for definition in self._registry.list()
        )

    def assign(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        role_id: str,
        request: ServiceRoleAssignmentUpdate,
    ) -> ServiceRoleAssignment:
        from app.provider_observability import (
            emit_provider_record,
            provider_span,
            set_provider_span_result,
        )

        attrs = {
            "provider.capability": request.target.capability,
            "provider.provider_id": request.target.provider_id,
            "provider.role_id": role_id,
        }
        with provider_span("provider.service_role.assign", attrs) as span:
            try:
                assignment = self._assign(
                    organization_id=organization_id,
                    actor_user_id=actor_user_id,
                    role_id=role_id,
                    request=request,
                )
            except (UnknownServiceRoleError, RoleEligibilityError):
                set_provider_span_result(
                    span,
                    result="rejected",
                    reason_code="provider.service_role_ineligible",
                )
                raise
            except ServiceRoleVersionError:
                set_provider_span_result(
                    span,
                    result="rejected",
                    reason_code="provider.service_role_assignment_stale",
                )
                raise
            except BaseException:
                set_provider_span_result(
                    span,
                    result="failed",
                    reason_code="provider.service_role_assignment_failed",
                )
                raise
            set_provider_span_result(span, result="ok")
            emit_provider_record(
                "provider.service_role.assigned",
                {
                    **attrs,
                    "provider.result": "ok",
                    "provider.connection_revision_present": True,
                    "provider.catalog_revision_present": True,
                    "provider.policy_revision_present": True,
                },
            )
            return assignment

    def _assign(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        role_id: str,
        request: ServiceRoleAssignmentUpdate,
    ) -> ServiceRoleAssignment:
        definition = self._registry.get(role_id)
        current = self._store.get(organization_id, role_id)
        current_version = current.version if current is not None else 0
        if current_version != request.expected_version:
            raise ServiceRoleVersionError(current.version if current is not None else None)

        connection = self._load_connection(organization_id, request.connection_public_id)
        if connection is None or connection.organization_id != organization_id:
            raise RoleEligibilityError("connection is unavailable")
        if not connection.enabled or connection.status != "connected":
            raise RoleEligibilityError("connection is not connected")
        if definition.capability not in connection.capabilities:
            raise RoleEligibilityError("connection capability is incompatible")
        if request.target.capability != definition.capability:
            raise RoleEligibilityError("target capability is incompatible")
        if request.target.provider_id != connection.provider_id:
            raise RoleEligibilityError("target provider does not match the connection")

        policy = self._load_policy(organization_id, request.target)
        if policy is None or policy.organization_id != organization_id or not policy.enabled:
            raise RoleEligibilityError("target is not enabled")
        if policy.target_fingerprint != target_fingerprint(request.target):
            raise RoleEligibilityError("target policy is stale")
        facts = self._lookup_target_facts(request.target)
        if facts is None or canonical_target_json(facts.target) != canonical_target_json(
            request.target
        ):
            raise RoleEligibilityError("target is unavailable")
        self._validate_target(definition, facts)
        settings = self._validate_settings(definition, request.settings)
        readiness = self._load_readiness(connection, request.target)
        if readiness.target_fingerprint != target_fingerprint(request.target):
            raise RoleEligibilityError("target readiness is stale")
        if not getattr(readiness, definition.required_readiness):
            raise RoleEligibilityError("target does not meet required readiness")
        source_verification = (
            readiness.voice_verification_public_id
            if definition.required_readiness == "voice_verified"
            else readiness.runtime_verification_public_id
        )
        if source_verification is None:
            raise RoleEligibilityError("target readiness evidence is unavailable")

        now = _now()
        assignment = ServiceRoleAssignment(
            organization_id=organization_id,
            role_id=role_id,
            connection_public_id=connection.public_id,
            connection_version=connection.version,
            target=request.target,
            target_fingerprint=target_fingerprint(request.target),
            settings=settings,
            definition_revision=definition.definition_revision,
            catalog_composition_revision=policy.composition_revision,
            descriptor_revision=facts.descriptor_revision,
            policy_version=policy.version,
            source_verification_public_id=source_verification,
            version=current_version + 1,
            created_by_user_id=current.created_by_user_id if current else actor_user_id,
            updated_by_user_id=actor_user_id,
            created_at=current.created_at if current else now,
            updated_at=now,
        )
        return self._store.compare_and_set(
            assignment,
            expected_version=request.expected_version,
        )

    def clear(self, *, organization_id: str, role_id: str, expected_version: int) -> None:
        self._registry.get(role_id)
        self._store.delete(organization_id, role_id, expected_version=expected_version)

    @staticmethod
    def _validate_settings(
        definition: ServiceRoleDefinition,
        raw: Mapping[str, object],
    ) -> Mapping[str, object]:
        if definition.role_id != "voice.response":
            if raw:
                raise RoleEligibilityError("service role settings are closed")
            return {}
        if set(raw) - {"max_output_tokens"}:
            raise RoleEligibilityError("service role setting is not allowed")
        value = raw.get("max_output_tokens", 512)
        if isinstance(value, bool) or not isinstance(value, int) or not 64 <= value <= 2048:
            raise RoleEligibilityError("max_output_tokens is out of range")
        return {"max_output_tokens": value}

    @staticmethod
    def _validate_target(
        definition: ServiceRoleDefinition,
        facts: RoleTargetFacts,
    ) -> None:
        target = facts.target
        if definition.role_id == "voice.transcription":
            if not isinstance(target, SttTarget):
                raise RoleEligibilityError("voice transcription requires an STT target")
            if (
                target.provider_id != "soniox"
                or target.service_id != "soniox.streaming-stt"
                or target.model_id != "stt-rt-v5"
            ):
                raise RoleEligibilityError("voice transcription target is not eligible")
            if not (facts.streaming and facts.interim_results and facts.final_results):
                raise RoleEligibilityError("voice transcription traits are incomplete")
        elif definition.role_id == "voice.response":
            if not isinstance(target, LlmTarget) or target.variant_id is None:
                raise RoleEligibilityError("voice response requires an exact LLM variant")
            if not (facts.streaming and facts.cancellation and facts.session_affinity):
                raise RoleEligibilityError("voice response traits are incomplete")
            if facts.reasoning_behavior not in {"low", "bounded"}:
                raise RoleEligibilityError("voice response reasoning is not bounded")
            if facts.structured_output_required:
                raise RoleEligibilityError("voice response cannot require structured output")
        elif definition.role_id == "voice.synthesis":
            if not isinstance(target, TtsTarget):
                raise RoleEligibilityError("voice synthesis requires a TTS target")
            if not (facts.streaming and facts.cancellation and facts.interruption):
                raise RoleEligibilityError("voice synthesis traits are incomplete")
        else:  # pragma: no cover - registry construction makes this unreachable
            raise UnknownServiceRoleError("service role is unavailable")
