"""Durable Voice Profile domain authority and deterministic fake implementation."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import json
import secrets
import threading
from typing import TYPE_CHECKING, Literal, Protocol

from app.provider_resolution import (
    ProviderConnectionResolver,
    ProviderResolutionError,
    ResolverContext,
)
from app.provider_verification import ProviderVerification, ProviderVerificationService
from app.schemas.organization_voice import (
    VoiceDefaultUpdateRequest,
    VoiceProfileBehaviorV1,
    VoiceProfileCreateRequest,
    VoiceProfilePatchRequest,
)
from app.voice_runtime.contracts import (
    add_voice_counter,
    set_voice_span_result,
    voice_span,
)

if TYPE_CHECKING:
    from app.voice_runtime.session_manager import PreparedVoiceProfileAuthority


VOICE_ROLE_IDS = (
    "voice.transcription",
    "voice.response",
    "voice.synthesis",
)
VoiceRoleId = Literal["voice.transcription", "voice.response", "voice.synthesis"]


def _now() -> datetime:
    return datetime.now(UTC)


class VoiceProfileError(RuntimeError):
    code = "voice.profile_invalid"


class VoiceProfileNotFoundError(VoiceProfileError):
    code = "voice.profile_not_found"


class VoiceProfileConflictError(VoiceProfileError):
    code = "voice.profile_conflict"


class VoiceProfileInUseError(VoiceProfileError):
    code = "voice.profile_in_use"


class VoiceProfileIneligibleError(VoiceProfileError):
    code = "voice.profile_ineligible"


class VoiceProfileVersionError(VoiceProfileError):
    code = "voice.profile_version_conflict"

    def __init__(self, current_revision: int | None) -> None:
        super().__init__(self.code)
        self.current_revision = current_revision


class VoiceDefaultVersionError(VoiceProfileError):
    code = "voice.default_version_conflict"

    def __init__(self, current_revision: int | None) -> None:
        super().__init__(self.code)
        self.current_revision = current_revision


@dataclass(frozen=True, slots=True)
class VoiceRoleSnapshot:
    organization_id: str
    role_id: VoiceRoleId
    definition_revision: str
    assignment_revision: int
    readiness_revision: str
    catalog_composition_revision: str
    adapter_revision: str
    runtime_revision: str

    def __post_init__(self) -> None:
        if self.role_id not in VOICE_ROLE_IDS:
            raise ValueError("voice role is not finite")
        if self.assignment_revision <= 0:
            raise ValueError("voice assignment revision must be positive")
        for value in (
            self.definition_revision,
            self.readiness_revision,
            self.catalog_composition_revision,
            self.adapter_revision,
            self.runtime_revision,
        ):
            if not value.strip() or len(value) > 256:
                raise ValueError("voice role revision is invalid")


@dataclass(frozen=True, slots=True)
class VoiceVerificationMeasurements:
    passed: bool
    safe_reason: str | None
    first_transcript_latency_ms: int
    first_audio_latency_ms: int
    cancellation_latency_ms: int
    session_affinity_turns: int

    def __post_init__(self) -> None:
        if self.passed == (self.safe_reason is not None):
            raise ValueError("passed and safe_reason must be consistent")
        if self.safe_reason is not None and (
            not self.safe_reason.startswith("voice.") or len(self.safe_reason) > 120
        ):
            raise ValueError("safe_reason is not a closed voice reason")
        if not 0 <= self.first_transcript_latency_ms <= 120_000:
            raise ValueError("first transcript latency is out of range")
        if not 0 <= self.first_audio_latency_ms <= 120_000:
            raise ValueError("first audio latency is out of range")
        if not 0 <= self.cancellation_latency_ms <= 30_000:
            raise ValueError("cancellation latency is out of range")
        if not 0 <= self.session_affinity_turns <= 1_000:
            raise ValueError("session affinity measurement is out of range")


@dataclass(frozen=True, slots=True)
class VoiceProfile:
    public_id: str
    organization_id: str
    name: str
    enabled: bool
    behavior: VoiceProfileBehaviorV1
    transcription_assignment_revision: int
    response_assignment_revision: int
    synthesis_assignment_revision: int
    revision: int
    created_by_user_id: str
    updated_by_user_id: str
    created_at: datetime
    updated_at: datetime

    @property
    def assignment_versions(self) -> Mapping[VoiceRoleId, int]:
        return {
            "voice.transcription": self.transcription_assignment_revision,
            "voice.response": self.response_assignment_revision,
            "voice.synthesis": self.synthesis_assignment_revision,
        }


@dataclass(frozen=True, slots=True)
class VoiceProfileDefault:
    organization_id: str
    profile_public_id: str
    profile_revision: int
    revision: int
    updated_by_user_id: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class VoiceProfileVerification:
    public_id: str
    organization_id: str
    profile_public_id: str
    profile_revision: int
    role_snapshots: tuple[VoiceRoleSnapshot, VoiceRoleSnapshot, VoiceRoleSnapshot]
    verification_kind: Literal["whole_profile"]
    verification_version: int
    measurements: VoiceVerificationMeasurements
    actor_user_id: str
    created_at: datetime

    def snapshot(self, role_id: VoiceRoleId) -> VoiceRoleSnapshot:
        for value in self.role_snapshots:
            if value.role_id == role_id:
                return value
        raise RuntimeError("voice verification role snapshot is incomplete")


@dataclass(frozen=True, slots=True)
class VoiceProfileView:
    profile: VoiceProfile
    verified: bool
    default: bool


@dataclass(frozen=True, slots=True)
class ResolvedVoiceProfile:
    profile: VoiceProfile
    role_snapshots: tuple[VoiceRoleSnapshot, VoiceRoleSnapshot, VoiceRoleSnapshot]

    def snapshot(self, role_id: VoiceRoleId) -> VoiceRoleSnapshot:
        for value in self.role_snapshots:
            if value.role_id == role_id:
                return value
        raise RuntimeError("resolved Voice Profile role snapshot is incomplete")


class VoiceProfileStore(Protocol):
    def list(self, organization_id: str) -> tuple[VoiceProfile, ...]: ...

    def get(self, organization_id: str, public_id: str) -> VoiceProfile | None: ...

    def compare_and_set(
        self,
        profile: VoiceProfile,
        *,
        expected_revision: int,
    ) -> VoiceProfile: ...

    def delete(
        self,
        organization_id: str,
        public_id: str,
        *,
        expected_revision: int,
    ) -> None: ...

    def get_default(self, organization_id: str) -> VoiceProfileDefault | None: ...

    def compare_and_set_default(
        self,
        value: VoiceProfileDefault,
        *,
        expected_revision: int,
    ) -> VoiceProfileDefault: ...

    def append_verification(
        self,
        value: VoiceProfileVerification,
    ) -> VoiceProfileVerification: ...

    def latest_verification(
        self,
        organization_id: str,
        profile_public_id: str,
    ) -> VoiceProfileVerification | None: ...


class InMemoryVoiceProfileStore:
    """Deterministic fake only; production wiring uses PostgreSQL."""

    def __init__(self) -> None:
        self._profiles: dict[tuple[str, str], VoiceProfile] = {}
        self._defaults: dict[str, VoiceProfileDefault] = {}
        self._verifications: list[VoiceProfileVerification] = []
        self._lock = threading.RLock()

    def list(self, organization_id: str) -> tuple[VoiceProfile, ...]:
        with self._lock:
            return tuple(
                sorted(
                    (
                        profile
                        for (profile_org, _), profile in self._profiles.items()
                        if profile_org == organization_id
                    ),
                    key=lambda value: (value.name.casefold(), value.public_id),
                )
            )

    def get(self, organization_id: str, public_id: str) -> VoiceProfile | None:
        with self._lock:
            return self._profiles.get((organization_id, public_id))

    def compare_and_set(
        self,
        profile: VoiceProfile,
        *,
        expected_revision: int,
    ) -> VoiceProfile:
        key = (profile.organization_id, profile.public_id)
        with self._lock:
            current = self._profiles.get(key)
            current_revision = current.revision if current is not None else 0
            if current_revision != expected_revision:
                raise VoiceProfileVersionError(current.revision if current is not None else None)
            for (organization_id, public_id), candidate in self._profiles.items():
                if (
                    organization_id == profile.organization_id
                    and public_id != profile.public_id
                    and candidate.name.casefold() == profile.name.casefold()
                ):
                    raise VoiceProfileConflictError("voice profile name already exists")
            self._profiles[key] = profile
            return profile

    def delete(
        self,
        organization_id: str,
        public_id: str,
        *,
        expected_revision: int,
    ) -> None:
        key = (organization_id, public_id)
        with self._lock:
            current = self._profiles.get(key)
            if current is None or current.revision != expected_revision:
                raise VoiceProfileVersionError(current.revision if current is not None else None)
            if any(
                value.organization_id == organization_id and value.profile_public_id == public_id
                for value in self._verifications
            ):
                raise VoiceProfileInUseError("verified Voice Profiles retain their evidence")
            del self._profiles[key]

    def get_default(self, organization_id: str) -> VoiceProfileDefault | None:
        with self._lock:
            return self._defaults.get(organization_id)

    def compare_and_set_default(
        self,
        value: VoiceProfileDefault,
        *,
        expected_revision: int,
    ) -> VoiceProfileDefault:
        with self._lock:
            current = self._defaults.get(value.organization_id)
            current_revision = current.revision if current is not None else 0
            if current_revision != expected_revision:
                raise VoiceDefaultVersionError(current.revision if current is not None else None)
            self._defaults[value.organization_id] = value
            return value

    def append_verification(
        self,
        value: VoiceProfileVerification,
    ) -> VoiceProfileVerification:
        with self._lock:
            if any(item.public_id == value.public_id for item in self._verifications):
                raise VoiceProfileConflictError("voice verification already exists")
            self._verifications.append(value)
            return value

    def latest_verification(
        self,
        organization_id: str,
        profile_public_id: str,
    ) -> VoiceProfileVerification | None:
        with self._lock:
            values = [
                value
                for value in self._verifications
                if value.organization_id == organization_id
                and value.profile_public_id == profile_public_id
            ]
            return values[-1] if values else None


LoadVoiceRoleSnapshot = Callable[[str, VoiceRoleId], VoiceRoleSnapshot | None]
VoiceProfileVerifier = Callable[
    [VoiceProfile, tuple[VoiceRoleSnapshot, VoiceRoleSnapshot, VoiceRoleSnapshot]],
    Awaitable[VoiceVerificationMeasurements],
]


class VoiceProfileService:
    def __init__(
        self,
        store: VoiceProfileStore,
        *,
        load_role_snapshot: LoadVoiceRoleSnapshot,
        verifier: VoiceProfileVerifier,
        is_profile_active: Callable[[str, str], bool] | None = None,
    ) -> None:
        self._store = store
        self._load_role_snapshot = load_role_snapshot
        self._verifier = verifier
        self._is_profile_active = is_profile_active or (lambda _org, _profile: False)

    def list(self, *, organization_id: str) -> tuple[VoiceProfileView, ...]:
        default = self._store.get_default(organization_id)
        values: list[VoiceProfileView] = []
        for profile in self._store.list(organization_id):
            values.append(
                VoiceProfileView(
                    profile=profile,
                    verified=self._is_verified(profile),
                    default=(
                        default is not None and default.profile_public_id == profile.public_id
                    ),
                )
            )
        return tuple(values)

    def get(self, *, organization_id: str, public_id: str) -> VoiceProfileView | None:
        profile = self._store.get(organization_id, public_id)
        if profile is None:
            return None
        default = self._store.get_default(organization_id)
        return VoiceProfileView(
            profile=profile,
            verified=self._is_verified(profile),
            default=default is not None and default.profile_public_id == profile.public_id,
        )

    def get_default(self, *, organization_id: str) -> VoiceProfileDefault | None:
        return self._store.get_default(organization_id)

    def create(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        request: VoiceProfileCreateRequest,
    ) -> VoiceProfileView:
        snapshots = self._capture_roles(
            organization_id,
            request.expected_assignment_versions.as_role_mapping(),
        )
        now = _now()
        profile = VoiceProfile(
            public_id=f"vp_{secrets.token_hex(16)}",
            organization_id=organization_id,
            name=request.name,
            enabled=request.enabled,
            behavior=request.behavior,
            transcription_assignment_revision=snapshots[0].assignment_revision,
            response_assignment_revision=snapshots[1].assignment_revision,
            synthesis_assignment_revision=snapshots[2].assignment_revision,
            revision=1,
            created_by_user_id=actor_user_id,
            updated_by_user_id=actor_user_id,
            created_at=now,
            updated_at=now,
        )
        stored = self._store.compare_and_set(profile, expected_revision=0)
        return VoiceProfileView(profile=stored, verified=False, default=False)

    def patch(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        public_id: str,
        request: VoiceProfilePatchRequest,
    ) -> VoiceProfileView:
        current = self._store.get(organization_id, public_id)
        if current is None:
            raise VoiceProfileNotFoundError("Voice Profile not found")
        if current.revision != request.expected_revision:
            raise VoiceProfileVersionError(current.revision)
        assignments = current.assignment_versions
        if request.recapture_expected_assignment_versions is not None:
            snapshots = self._capture_roles(
                organization_id,
                request.recapture_expected_assignment_versions.as_role_mapping(),
            )
            assignments = {snapshot.role_id: snapshot.assignment_revision for snapshot in snapshots}
        updated = VoiceProfile(
            public_id=current.public_id,
            organization_id=current.organization_id,
            name=request.name if request.name is not None else current.name,
            enabled=request.enabled if request.enabled is not None else current.enabled,
            behavior=request.behavior if request.behavior is not None else current.behavior,
            transcription_assignment_revision=assignments["voice.transcription"],
            response_assignment_revision=assignments["voice.response"],
            synthesis_assignment_revision=assignments["voice.synthesis"],
            revision=current.revision + 1,
            created_by_user_id=current.created_by_user_id,
            updated_by_user_id=actor_user_id,
            created_at=current.created_at,
            updated_at=_now(),
        )
        stored = self._store.compare_and_set(
            updated,
            expected_revision=request.expected_revision,
        )
        default = self._store.get_default(organization_id)
        return VoiceProfileView(
            profile=stored,
            verified=False,
            default=default is not None and default.profile_public_id == public_id,
        )

    def delete(
        self,
        *,
        organization_id: str,
        public_id: str,
        expected_revision: int,
    ) -> None:
        current = self._store.get(organization_id, public_id)
        if current is None:
            raise VoiceProfileNotFoundError("Voice Profile not found")
        default = self._store.get_default(organization_id)
        if default is not None and default.profile_public_id == public_id:
            raise VoiceProfileInUseError("default Voice Profile cannot be deleted")
        if self._is_profile_active(organization_id, public_id):
            raise VoiceProfileInUseError("active Voice Profile cannot be deleted")
        self._store.delete(
            organization_id,
            public_id,
            expected_revision=expected_revision,
        )

    def set_default(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        request: VoiceDefaultUpdateRequest,
    ) -> VoiceProfileDefault:
        profile = self._store.get(organization_id, request.profile_public_id)
        if profile is None:
            raise VoiceProfileNotFoundError("Voice Profile not found")
        if profile.revision != request.expected_profile_revision:
            raise VoiceProfileVersionError(profile.revision)
        if not profile.enabled or not self._is_verified(profile):
            raise VoiceProfileIneligibleError("Voice Profile is not current and verified")
        current = self._store.get_default(organization_id)
        current_revision = current.revision if current is not None else 0
        if current_revision != request.expected_default_revision:
            raise VoiceDefaultVersionError(current.revision if current is not None else None)
        value = VoiceProfileDefault(
            organization_id=organization_id,
            profile_public_id=profile.public_id,
            profile_revision=profile.revision,
            revision=current_revision + 1,
            updated_by_user_id=actor_user_id,
            updated_at=_now(),
        )
        return self._store.compare_and_set_default(
            value,
            expected_revision=request.expected_default_revision,
        )

    async def verify_events(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        public_id: str,
        expected_profile_revision: int,
    ) -> AsyncIterator[dict[str, object]]:
        with voice_span(
            "voice.profile.verify",
            {
                "voice.capability": "voice",
                "voice.phase": "whole_profile",
                "voice.profile_revision_present": expected_profile_revision > 0,
            },
        ) as span:
            try:
                async for event in self._verify_events(
                    organization_id=organization_id,
                    actor_user_id=actor_user_id,
                    public_id=public_id,
                    expected_profile_revision=expected_profile_revision,
                ):
                    terminal = event.get("event")
                    if terminal == "passed":
                        set_voice_span_result(span, result="passed")
                    elif terminal == "failed":
                        set_voice_span_result(
                            span,
                            result="failed",
                            reason_code=str(
                                event.get("safe_reason") or "voice.profile_verification_failed"
                            ),
                        )
                    yield event
            except VoiceProfileError as error:
                set_voice_span_result(span, result="rejected", reason_code=error.code)
                raise

    async def _verify_events(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        public_id: str,
        expected_profile_revision: int,
    ) -> AsyncIterator[dict[str, object]]:
        profile = self._store.get(organization_id, public_id)
        if profile is None:
            raise VoiceProfileNotFoundError("Voice Profile not found")
        if profile.revision != expected_profile_revision:
            raise VoiceProfileVersionError(profile.revision)
        snapshots = self._capture_roles(organization_id, profile.assignment_versions)
        yield {
            "event": "started",
            "profile_public_id": profile.public_id,
            "profile_revision": profile.revision,
        }
        measurements = await self._verifier(profile, snapshots)
        yield {
            "event": "measurement",
            "first_transcript_latency_ms": measurements.first_transcript_latency_ms,
            "first_audio_latency_ms": measurements.first_audio_latency_ms,
            "cancellation_latency_ms": measurements.cancellation_latency_ms,
            "session_affinity_turns": measurements.session_affinity_turns,
        }
        verification = VoiceProfileVerification(
            public_id=f"vpv_{secrets.token_hex(16)}",
            organization_id=organization_id,
            profile_public_id=profile.public_id,
            profile_revision=profile.revision,
            role_snapshots=snapshots,
            verification_kind="whole_profile",
            verification_version=1,
            measurements=measurements,
            actor_user_id=actor_user_id,
            created_at=_now(),
        )
        self._store.append_verification(verification)
        terminal: dict[str, object] = {
            "event": "passed" if measurements.passed else "failed",
            "verification_public_id": verification.public_id,
        }
        if measurements.safe_reason is not None:
            terminal["safe_reason"] = measurements.safe_reason
        yield terminal

    def resolve_current(
        self,
        *,
        organization_id: str,
        explicit_public_id: str | None,
        expected_revision: int,
    ) -> VoiceProfile:
        with voice_span(
            "voice.profile.resolve",
            {
                "voice.capability": "voice",
                "voice.phase": "explicit" if explicit_public_id is not None else "default",
                "voice.profile_revision_present": expected_revision > 0,
            },
        ) as span:
            try:
                profile = self._resolve_current(
                    organization_id=organization_id,
                    explicit_public_id=explicit_public_id,
                    expected_revision=expected_revision,
                )
            except VoiceProfileError as error:
                set_voice_span_result(span, result="rejected", reason_code=error.code)
                raise
            set_voice_span_result(span, result="resolved")
            return profile

    def _resolve_current(
        self,
        *,
        organization_id: str,
        explicit_public_id: str | None,
        expected_revision: int,
    ) -> VoiceProfile:
        if explicit_public_id is None:
            default = self._store.get_default(organization_id)
            if default is None:
                raise VoiceProfileIneligibleError("Voice Profile default is unavailable")
            public_id = default.profile_public_id
        else:
            public_id = explicit_public_id
        profile = self._store.get(organization_id, public_id)
        if profile is None:
            raise VoiceProfileNotFoundError("Voice Profile not found")
        if profile.revision != expected_revision:
            raise VoiceProfileVersionError(profile.revision)
        if not profile.enabled or not self._is_verified(profile):
            raise VoiceProfileIneligibleError("Voice Profile is not current and verified")
        default = self._store.get_default(organization_id)
        if explicit_public_id is None and (
            default is None or default.profile_revision != profile.revision
        ):
            raise VoiceProfileIneligibleError("Voice Profile default is stale")
        return profile

    def resolve_current_authority(
        self,
        *,
        organization_id: str,
        explicit_public_id: str | None,
        expected_revision: int,
    ) -> ResolvedVoiceProfile:
        profile = self.resolve_current(
            organization_id=organization_id,
            explicit_public_id=explicit_public_id,
            expected_revision=expected_revision,
        )
        return ResolvedVoiceProfile(
            profile=profile,
            role_snapshots=self._capture_roles(organization_id, profile.assignment_versions),
        )

    def _capture_roles(
        self,
        organization_id: str,
        expected: Mapping[VoiceRoleId, int],
    ) -> tuple[VoiceRoleSnapshot, VoiceRoleSnapshot, VoiceRoleSnapshot]:
        values: list[VoiceRoleSnapshot] = []
        for role_id in VOICE_ROLE_IDS:
            snapshot = self._load_role_snapshot(organization_id, role_id)
            if snapshot is None or snapshot.organization_id != organization_id:
                add_voice_counter(
                    "pdo.voice.service_role.rejections",
                    attrs={
                        "voice.capability": _capability_for_role(role_id),
                        "voice.role_id": role_id,
                        "voice.result": "rejected",
                        "voice.reason_code": "voice.service_role_unavailable",
                    },
                )
                raise VoiceProfileIneligibleError("Voice Profile role assignment is unavailable")
            if snapshot.assignment_revision != expected[role_id]:
                add_voice_counter(
                    "pdo.voice.service_role.rejections",
                    attrs={
                        "voice.capability": _capability_for_role(role_id),
                        "voice.role_id": role_id,
                        "voice.result": "rejected",
                        "voice.reason_code": "voice.service_role_stale",
                    },
                )
                raise VoiceProfileIneligibleError("Voice Profile role assignment is stale")
            values.append(snapshot)
        catalogs = {value.catalog_composition_revision for value in values}
        if len(catalogs) != 1:
            raise VoiceProfileIneligibleError("Voice Profile catalog revisions do not converge")
        return (values[0], values[1], values[2])

    def _is_verified(self, profile: VoiceProfile) -> bool:
        verification = self._store.latest_verification(
            profile.organization_id,
            profile.public_id,
        )
        if (
            verification is None
            or not verification.measurements.passed
            or verification.profile_revision != profile.revision
        ):
            return False
        try:
            current = self._capture_roles(profile.organization_id, profile.assignment_versions)
        except VoiceProfileError:
            return False
        return all(verification.snapshot(snapshot.role_id) == snapshot for snapshot in current)


def _capability_for_role(role_id: VoiceRoleId) -> str:
    return {
        "voice.transcription": "stt",
        "voice.response": "llm",
        "voice.synthesis": "tts",
    }[role_id]


def build_voice_role_snapshot_loader(
    *,
    resolver: ProviderConnectionResolver,
):
    """Resolve Voice Profile snapshots through the canonical execution authority."""

    def load(organization_id: str, role_id: VoiceRoleId) -> VoiceRoleSnapshot | None:
        if role_id not in VOICE_ROLE_IDS:
            return None
        harness_id = {
            "voice.transcription": "pipecat-stt",
            "voice.response": "provider-chat",
            "voice.synthesis": "pipecat-tts",
        }[role_id]
        try:
            binding = resolver.resolve_service_role(
                ResolverContext(
                    organization_id=organization_id,
                    user_id="system:voice-profile",
                    purpose="voice.session",
                    harness_id=harness_id,
                ),
                role_id,
            )
        except ProviderResolutionError:
            return None
        resolved = binding.llm_plan or binding.speech_binding
        if resolved is None:
            return None
        return VoiceRoleSnapshot(
            organization_id=organization_id,
            role_id=role_id,
            definition_revision=binding.definition_revision,
            assignment_revision=binding.assignment_version,
            readiness_revision=resolved.readiness_verification_public_id,
            catalog_composition_revision=resolved.catalog_composition_revision,
            adapter_revision=resolved.adapter_hash,
            runtime_revision=resolved.runtime_revision,
        )

    return load


async def attended_profile_verifier_required(
    _profile: VoiceProfile,
    _snapshots: tuple[VoiceRoleSnapshot, VoiceRoleSnapshot, VoiceRoleSnapshot],
) -> VoiceVerificationMeasurements:
    """Fail closed until the attended joined-profile verifier is explicitly mounted."""

    return VoiceVerificationMeasurements(
        passed=False,
        safe_reason="voice.attended_profile_verification_required",
        first_transcript_latency_ms=0,
        first_audio_latency_ms=0,
        cancellation_latency_ms=0,
        session_affinity_turns=0,
    )


def default_voice_profile_verifier() -> VoiceProfileVerifier:
    return attended_profile_verifier_required


def build_attended_voice_profile_verifier(
    verifications: ProviderVerificationService,
) -> VoiceProfileVerifier:
    """Join three exact attended target records into one whole-profile proof."""

    async def verify(
        profile: VoiceProfile,
        snapshots: tuple[VoiceRoleSnapshot, VoiceRoleSnapshot, VoiceRoleSnapshot],
    ) -> VoiceVerificationMeasurements:
        by_role = {snapshot.role_id: snapshot for snapshot in snapshots}
        records: dict[VoiceRoleId, ProviderVerification] = {}
        expected_capability = {
            "voice.transcription": "stt",
            "voice.response": "llm",
            "voice.synthesis": "tts",
        }
        for role_id in VOICE_ROLE_IDS:
            snapshot = by_role.get(role_id)
            record = (
                verifications.get(snapshot.readiness_revision)
                if snapshot is not None
                else None
            )
            if (
                snapshot is None
                or record is None
                or record.organization_id != profile.organization_id
                or record.public_id != snapshot.readiness_revision
                or record.verification_kind != "voice"
                or not record.passed
                or record.safe_error_code is not None
                or record.capability != expected_capability[role_id]
                or record.catalog_composition_revision
                != snapshot.catalog_composition_revision
                or record.adapter_hash != snapshot.adapter_revision
                or record.runtime_revision != snapshot.runtime_revision
            ):
                return _failed_profile_measurements("voice.attended_evidence_stale")
            records[role_id] = record

        stt = records["voice.transcription"].metrics
        llm = records["voice.response"].metrics
        tts = records["voice.synthesis"].metrics
        required = (
            _positive_metric(stt, "first_token_latency_ms"),
            _positive_metric(llm, "first_token_latency_ms"),
            _bounded_metric(llm, "cancellation_latency_ms"),
            _integer_metric(llm, "session_affinity_turns"),
            _positive_metric(tts, "first_token_latency_ms"),
            _bounded_metric(tts, "cancellation_latency_ms"),
            _integer_metric(tts, "stream_chunk_count"),
        )
        if any(value is None for value in required):
            return _failed_profile_measurements(
                "voice.attended_measurements_incomplete"
            )
        (
            transcript_ms,
            response_ms,
            llm_cancel_ms,
            affinity_turns,
            audio_ms,
            tts_cancel_ms,
            audio_chunks,
        ) = (int(round(value)) for value in required if value is not None)
        passed = bool(
            stt.get("known_phrase_match") is True
            and stt.get("cleanup_ok") is True
            and transcript_ms <= 3_000
            and response_ms <= 3_000
            and llm_cancel_ms <= 1_000
            and llm.get("session_affinity_ok") is True
            and affinity_turns >= 2
            and tts.get("playable_audio_ok") is True
            and tts.get("interruption_ok") is True
            and tts.get("cleanup_ok") is True
            and audio_ms <= 1_000
            and tts_cancel_ms <= 1_000
            and audio_chunks > 0
        )
        return VoiceVerificationMeasurements(
            passed=passed,
            safe_reason=None if passed else "voice.attended_threshold_failed",
            first_transcript_latency_ms=transcript_ms,
            first_audio_latency_ms=audio_ms,
            cancellation_latency_ms=max(llm_cancel_ms, tts_cancel_ms),
            session_affinity_turns=affinity_turns,
        )

    return verify


def _failed_profile_measurements(reason: str) -> VoiceVerificationMeasurements:
    return VoiceVerificationMeasurements(
        passed=False,
        safe_reason=reason,
        first_transcript_latency_ms=0,
        first_audio_latency_ms=0,
        cancellation_latency_ms=0,
        session_affinity_turns=0,
    )


def _bounded_metric(metrics: Mapping[str, int | float | bool], key: str) -> float | None:
    value = metrics.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    numeric = float(value)
    return numeric if 0 <= numeric <= 120_000 else None


def _positive_metric(metrics: Mapping[str, int | float | bool], key: str) -> float | None:
    value = _bounded_metric(metrics, key)
    return value if value is not None and value > 0 else None


def _integer_metric(metrics: Mapping[str, int | float | bool], key: str) -> int | None:
    value = metrics.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def prepare_voice_profile_authority(
    service: VoiceProfileService,
    *,
    organization_id: str,
    explicit_public_id: str | None,
    expected_revision: int,
) -> "PreparedVoiceProfileAuthority":
    from app.voice_runtime.session_manager import PreparedVoiceProfileAuthority

    resolved = service.resolve_current_authority(
        organization_id=organization_id,
        explicit_public_id=explicit_public_id,
        expected_revision=expected_revision,
    )
    transcription = resolved.snapshot("voice.transcription")
    response = resolved.snapshot("voice.response")
    synthesis = resolved.snapshot("voice.synthesis")
    return PreparedVoiceProfileAuthority(
        public_id=resolved.profile.public_id,
        revision=resolved.profile.revision,
        behavior=resolved.profile.behavior,
        transcription_assignment_revision=transcription.assignment_revision,
        response_assignment_revision=response.assignment_revision,
        synthesis_assignment_revision=synthesis.assignment_revision,
        transcription_readiness_revision=transcription.readiness_revision,
        response_readiness_revision=response.readiness_revision,
        synthesis_readiness_revision=synthesis.readiness_revision,
        catalog_composition_revision=transcription.catalog_composition_revision,
        runtime_revision=_runtime_set_revision(resolved),
    )


def _runtime_set_revision(resolved: ResolvedVoiceProfile) -> str:
    payload = [
        {
            "role_id": snapshot.role_id,
            "adapter_revision": snapshot.adapter_revision,
            "runtime_revision": snapshot.runtime_revision,
        }
        for snapshot in resolved.role_snapshots
    ]
    digest = sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"voice-runtime-set:{digest}"
