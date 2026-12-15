"""Append-only exact-target verification and derived readiness projections."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import math
import secrets
import threading
from typing import Mapping, Protocol

from app.schemas.provider_connections import CatalogTarget, target_fingerprint


SAFE_METRICS = frozenset(
    {
        "first_token_latency_ms",
        "end_to_end_latency_ms",
        "cancellation_latency_ms",
        "stream_chunk_count",
        "session_affinity_ok",
        "interruption_ok",
        "known_phrase_match",
        "playable_audio_ok",
        "cleanup_ok",
        "session_affinity_turns",
    }
)
SAFE_PREREQUISITES = frozenset({"cataloged", "packaged", "connected", "target_enabled"})


class VerificationValidationError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ReadinessContext:
    organization_id: str
    connection_public_id: str
    connection_version: int
    capability: str
    target: CatalogTarget
    cataloged: bool
    packaged: bool
    connected: bool
    target_enabled: bool
    catalog_composition_revision: str
    descriptor_revision: str
    adapter_id: str
    adapter_hash: str
    runtime_revision: str
    policy_revision: str

    @property
    def target_fingerprint(self) -> str:
        return target_fingerprint(self.target)


@dataclass(frozen=True, slots=True)
class TrustedVerificationResult:
    context: ReadinessContext
    verification_kind: str
    passed: bool
    prerequisites: Mapping[str, bool]
    metrics: Mapping[str, int | float | bool]
    safe_error_code: str | None
    verifier_version: str
    actor_user_id: str

    @classmethod
    def create(
        cls,
        *,
        context: ReadinessContext,
        verification_kind: str,
        passed: bool,
        prerequisites: Mapping[str, bool],
        metrics: Mapping[str, int | float | bool],
        safe_error_code: str | None,
        verifier_version: str,
        actor_user_id: str,
    ) -> TrustedVerificationResult:
        return cls(
            context=context,
            verification_kind=verification_kind,
            passed=passed,
            prerequisites=dict(prerequisites),
            metrics=dict(metrics),
            safe_error_code=safe_error_code,
            verifier_version=verifier_version,
            actor_user_id=actor_user_id,
        )


@dataclass(frozen=True, slots=True)
class ProviderVerification:
    public_id: str
    organization_id: str
    connection_public_id: str
    connection_version: int
    capability: str
    target_fingerprint: str
    catalog_composition_revision: str
    descriptor_revision: str
    adapter_id: str
    adapter_hash: str
    runtime_revision: str
    policy_revision: str
    verification_kind: str
    prerequisites: Mapping[str, bool]
    metrics: Mapping[str, int | float | bool]
    passed: bool
    safe_error_code: str | None
    verifier_version: str
    actor_user_id: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ProviderReadiness:
    target_fingerprint: str
    cataloged: bool
    packaged: bool
    connected: bool
    runtime_verified: bool
    voice_verified: bool
    runtime_verification_public_id: str | None
    voice_verification_public_id: str | None
    reason_codes: tuple[str, ...]


class ProviderVerificationStore(Protocol):
    def append(self, record: ProviderVerification) -> ProviderVerification: ...

    def get(self, public_id: str) -> ProviderVerification | None: ...

    def list_for_target(
        self,
        connection_public_id: str,
        target_fingerprint: str,
    ) -> tuple[ProviderVerification, ...]: ...

    def list_for_connection(
        self,
        connection_public_id: str,
    ) -> tuple[ProviderVerification, ...]: ...


class InMemoryProviderVerificationStore:
    """Append-only deterministic fixture. SQLAlchemy owns production rows."""

    def __init__(self) -> None:
        self._records: list[ProviderVerification] = []
        self._lock = threading.RLock()

    def append(self, record: ProviderVerification) -> ProviderVerification:
        with self._lock:
            if any(existing.public_id == record.public_id for existing in self._records):
                raise VerificationValidationError("duplicate verification identity")
            self._records.append(record)
        return record

    def get(self, public_id: str) -> ProviderVerification | None:
        with self._lock:
            return next(
                (record for record in self._records if record.public_id == public_id),
                None,
            )

    def list_for_target(
        self,
        connection_public_id: str,
        target_fingerprint: str,
    ) -> tuple[ProviderVerification, ...]:
        with self._lock:
            return tuple(
                record
                for record in self._records
                if record.connection_public_id == connection_public_id
                and record.target_fingerprint == target_fingerprint
            )

    def list_all(self) -> tuple[ProviderVerification, ...]:
        with self._lock:
            return tuple(self._records)

    def list_for_connection(
        self,
        connection_public_id: str,
    ) -> tuple[ProviderVerification, ...]:
        with self._lock:
            return tuple(
                record
                for record in self._records
                if record.connection_public_id == connection_public_id
            )


class ProviderVerificationService:
    def __init__(self, store: ProviderVerificationStore) -> None:
        self._store = store

    def record(self, result: TrustedVerificationResult) -> ProviderReadiness:
        self._validate_result(result)
        context = result.context
        record = ProviderVerification(
            public_id=f"pv_{secrets.token_hex(16)}",
            organization_id=context.organization_id,
            connection_public_id=context.connection_public_id,
            connection_version=context.connection_version,
            capability=context.capability,
            target_fingerprint=context.target_fingerprint,
            catalog_composition_revision=context.catalog_composition_revision,
            descriptor_revision=context.descriptor_revision,
            adapter_id=context.adapter_id,
            adapter_hash=context.adapter_hash,
            runtime_revision=context.runtime_revision,
            policy_revision=context.policy_revision,
            verification_kind=result.verification_kind,
            prerequisites=dict(result.prerequisites),
            metrics=dict(result.metrics),
            passed=result.passed,
            safe_error_code=result.safe_error_code,
            verifier_version=result.verifier_version,
            actor_user_id=result.actor_user_id,
            created_at=_now(),
        )
        self._store.append(record)
        from app.provider_observability import emit_provider_record

        telemetry: dict[str, object] = {
            "provider.capability": context.capability,
            "provider.provider_id": context.target.provider_id,
            "provider.adapter_id": context.adapter_id,
            "provider.phase": result.verification_kind,
            "provider.result": "passed" if result.passed else "failed",
            "provider.connection_revision_present": True,
            "provider.catalog_revision_present": True,
            "provider.runtime_revision_present": True,
            "provider.policy_revision_present": True,
        }
        for source, destination in (
            ("service_id", "provider.service_id"),
            ("model_id", "provider.model_id"),
            ("variant_id", "provider.variant_id"),
            ("voice_id", "provider.voice_id"),
        ):
            value = getattr(context.target, source, None)
            if value:
                telemetry[destination] = str(value)
        if result.safe_error_code is not None:
            telemetry["provider.reason_code"] = result.safe_error_code
        emit_provider_record("provider.verification.recorded", telemetry)
        return self.current(context)

    def list_for_connection(
        self,
        connection_public_id: str,
    ) -> tuple[ProviderVerification, ...]:
        return self._store.list_for_connection(connection_public_id)

    def get(self, public_id: str) -> ProviderVerification | None:
        return self._store.get(public_id)

    def current(self, context: ReadinessContext) -> ProviderReadiness:
        cataloged = bool(context.cataloged)
        packaged = cataloged and bool(context.packaged)
        connected = packaged and bool(context.connected) and bool(context.target_enabled)
        records = self._store.list_for_target(
            context.connection_public_id,
            context.target_fingerprint,
        )
        exact = [record for record in records if self._matches(record, context)]
        latest_by_kind: dict[str, ProviderVerification] = {}
        for record in exact:
            previous = latest_by_kind.get(record.verification_kind)
            if previous is None or record.created_at >= previous.created_at:
                latest_by_kind[record.verification_kind] = record
        runtime_record = latest_by_kind.get("runtime")
        voice_record = latest_by_kind.get("voice")
        runtime_verified = connected and bool(runtime_record and runtime_record.passed)
        voice_verified = runtime_verified and bool(voice_record and voice_record.passed)

        reasons: list[str] = []
        if not cataloged:
            reasons.append("not_cataloged")
        elif not packaged:
            reasons.append("not_packaged")
        elif not context.target_enabled:
            reasons.append("target_disabled")
        elif not connected:
            reasons.append("not_connected")
        if connected and not runtime_verified:
            reasons.append(
                "runtime_verification_failed"
                if runtime_record is not None and not runtime_record.passed
                else "runtime_verification_missing"
            )
        if runtime_verified and not voice_verified:
            reasons.append(
                "voice_verification_failed"
                if voice_record is not None and not voice_record.passed
                else "voice_verification_missing"
            )
        return ProviderReadiness(
            target_fingerprint=context.target_fingerprint,
            cataloged=cataloged,
            packaged=packaged,
            connected=connected,
            runtime_verified=runtime_verified,
            voice_verified=voice_verified,
            runtime_verification_public_id=(runtime_record.public_id if runtime_verified else None),
            voice_verification_public_id=(voice_record.public_id if voice_verified else None),
            reason_codes=tuple(reasons),
        )

    @staticmethod
    def _matches(record: ProviderVerification, context: ReadinessContext) -> bool:
        return (
            record.organization_id == context.organization_id
            and record.connection_public_id == context.connection_public_id
            and record.connection_version == context.connection_version
            and record.capability == context.capability
            and record.target_fingerprint == context.target_fingerprint
            and record.catalog_composition_revision == context.catalog_composition_revision
            and record.descriptor_revision == context.descriptor_revision
            and record.adapter_id == context.adapter_id
            and record.adapter_hash == context.adapter_hash
            and record.runtime_revision == context.runtime_revision
            and record.policy_revision == context.policy_revision
        )

    @staticmethod
    def _validate_result(result: TrustedVerificationResult) -> None:
        if result.verification_kind not in {"runtime", "voice"}:
            raise VerificationValidationError("verification kind is invalid")
        if set(result.prerequisites) != SAFE_PREREQUISITES:
            raise VerificationValidationError("verification prerequisites are incomplete")
        if not all(isinstance(value, bool) for value in result.prerequisites.values()):
            raise VerificationValidationError("verification prerequisites must be boolean")
        if result.passed and not all(result.prerequisites.values()):
            raise VerificationValidationError("passing verification requires all prerequisites")
        if result.passed != (result.safe_error_code is None):
            raise VerificationValidationError("verification result and error code disagree")
        if set(result.metrics) - SAFE_METRICS:
            raise VerificationValidationError("verification metric is not allowed")
        for key, value in result.metrics.items():
            if not isinstance(value, (int, float, bool)):
                raise VerificationValidationError(
                    "verification metric must be bounded numeric data"
                )
            if isinstance(value, bool):
                continue
            if not math.isfinite(float(value)) or float(value) < 0 or float(value) > 1_000_000:
                raise VerificationValidationError("verification metric is out of range")
            if key == "stream_chunk_count" and not isinstance(value, int):
                raise VerificationValidationError("stream chunk count must be an integer")
            if key == "session_affinity_turns" and not isinstance(value, int):
                raise VerificationValidationError("session affinity turns must be an integer")
        if not result.verifier_version or len(result.verifier_version) > 120:
            raise VerificationValidationError("verifier version is invalid")
        if result.safe_error_code is not None and len(result.safe_error_code) > 120:
            raise VerificationValidationError("verification error code is invalid")
