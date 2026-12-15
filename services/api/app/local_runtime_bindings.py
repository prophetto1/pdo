"""Safe domain boundary for project-scoped local-runtime bindings."""

from __future__ import annotations

import hashlib
import re
import secrets
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Callable, Protocol


PROTOCOL_VERSION = 1
ENROLLMENT_LIFETIME = timedelta(minutes=10)
MAX_CONTROL_FRAME_BYTES = 1_048_576
FOUNDATION_CAPABILITIES = frozenset(
    {
        "runtime.health.read",
        "runtime.capabilities.read",
        "runtime.diagnostics.echo",
        "runtime.events.write",
    }
)
_SECRET_PATTERN = re.compile(r"^[A-Za-z0-9_-]{40,128}$")
_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class LocalRuntimeBindingError(RuntimeError):
    """Base class for safe local-runtime binding errors."""


class InvalidLocalRuntimeInputError(LocalRuntimeBindingError):
    pass


class EnrollmentDeniedError(LocalRuntimeBindingError):
    pass


class BindingAuthenticationError(LocalRuntimeBindingError):
    pass


class RevokedBindingError(BindingAuthenticationError):
    pass


class BindingNotFoundError(LocalRuntimeBindingError):
    pass


class ScopeMismatchError(LocalRuntimeBindingError):
    pass


class OutOfOrderClientFrameError(LocalRuntimeBindingError):
    pass


class ServerCursorError(LocalRuntimeBindingError):
    pass


@dataclass(frozen=True, slots=True, repr=False)
class EnrollmentGrant:
    enrollment_public_id: str
    enrollment_secret: str
    expires_at: datetime

    def __repr__(self) -> str:
        return (
            "EnrollmentGrant("
            f"enrollment_public_id={self.enrollment_public_id!r}, "
            f"expires_at={self.expires_at!r}, enrollment_secret=<redacted>)"
        )


@dataclass(frozen=True, slots=True)
class BindingView:
    binding_public_id: str
    organization_id: str
    project_id: str
    organization_public_id: str
    project_public_id: str
    created_by_user_id: str
    installation_id: str
    machine_label: str
    runtime_platform: str
    runtime_version: str
    protocol_version: int
    capabilities: tuple[str, ...]
    status: str
    last_accepted_client_sequence: int
    next_server_sequence: int
    last_acknowledged_server_sequence: int
    last_connected_at: datetime | None
    last_seen_at: datetime | None
    last_disconnected_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class RedeemedBinding:
    binding: BindingView
    binding_credential: str

    def __repr__(self) -> str:
        return f"RedeemedBinding(binding={self.binding!r}, binding_credential=<redacted>)"


@dataclass(frozen=True, slots=True)
class AuthenticatedBinding:
    binding_public_id: str
    organization_id: str
    project_id: str
    organization_public_id: str
    project_public_id: str
    created_by_user_id: str
    installation_id: str
    machine_label: str
    runtime_platform: str
    runtime_version: str
    protocol_version: int
    capabilities: tuple[str, ...]
    last_accepted_client_sequence: int
    last_acknowledged_server_sequence: int
    next_server_sequence: int


@dataclass(frozen=True, slots=True)
class ServerOutboxFrame:
    binding_public_id: str
    message_id: str
    sequence: int
    frame_kind: str
    serialized_frame: bytes
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ClientFrameAcceptance:
    accepted_sequence: int
    applied: bool


class LocalRuntimeBindingStore(Protocol):
    def create_enrollment(self, **kwargs) -> EnrollmentGrant: ...
    def redeem_enrollment(self, **kwargs) -> BindingView: ...
    def authenticate_binding(self, **kwargs) -> AuthenticatedBinding: ...


def utc_now() -> datetime:
    return datetime.now(UTC)


def _uuid(value: str, field: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError) as error:
        raise InvalidLocalRuntimeInputError(f"{field} must be a UUID") from error


def _safe_text(value: str, field: str, maximum: int) -> str:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > maximum:
        raise InvalidLocalRuntimeInputError(f"{field} is outside its allowed length")
    if any(unicodedata.category(character).startswith("C") for character in normalized):
        raise InvalidLocalRuntimeInputError(f"{field} contains a control character")
    return normalized


def _capabilities(values: tuple[str, ...]) -> tuple[str, ...]:
    normalized = tuple(str(value).strip() for value in values)
    if not normalized or len(normalized) != len(set(normalized)):
        raise InvalidLocalRuntimeInputError("capabilities must be nonempty and unique")
    if not set(normalized).issubset(FOUNDATION_CAPABILITIES):
        raise InvalidLocalRuntimeInputError("capabilities contain an unsupported value")
    return tuple(sorted(normalized))


def _new_secret() -> str:
    return secrets.token_urlsafe(32)


def _secret_hash(secret: str) -> str:
    if not _SECRET_PATTERN.fullmatch(str(secret or "")):
        raise InvalidLocalRuntimeInputError("credential has an invalid format")
    digest = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    if not _HASH_PATTERN.fullmatch(digest):
        raise AssertionError("SHA-256 digest invariant failed")
    return digest


class LocalRuntimeBindingService:
    def __init__(
        self,
        store: LocalRuntimeBindingStore,
        *,
        clock: Callable[[], datetime] = utc_now,
        secret_factory: Callable[[], str] = _new_secret,
    ) -> None:
        self._store = store
        self._clock = clock
        self._secret_factory = secret_factory

    def create_enrollment(
        self,
        *,
        organization_id: str,
        project_id: str,
        actor_user_id: str,
    ) -> EnrollmentGrant:
        now = self._clock()
        raw_secret = self._secret_factory()
        secret_hash = _secret_hash(raw_secret)
        return self._store.create_enrollment(
            organization_id=_uuid(organization_id, "organization_id"),
            project_id=_uuid(project_id, "project_id"),
            actor_user_id=_uuid(actor_user_id, "actor_user_id"),
            secret_hash=secret_hash,
            raw_secret=raw_secret,
            now=now,
            expires_at=now + ENROLLMENT_LIFETIME,
        )

    def redeem_enrollment(
        self,
        *,
        enrollment_secret: str,
        installation_id: str,
        machine_label: str,
        runtime_platform: str,
        runtime_version: str,
        protocol_version: int,
        capabilities: tuple[str, ...],
    ) -> RedeemedBinding:
        if runtime_platform != "windows":
            raise InvalidLocalRuntimeInputError("runtime_platform must be windows")
        if protocol_version != PROTOCOL_VERSION:
            raise InvalidLocalRuntimeInputError("protocol_version is unsupported")
        credential = self._secret_factory()
        binding = self._store.redeem_enrollment(
            enrollment_secret_hash=_secret_hash(enrollment_secret),
            binding_credential_hash=_secret_hash(credential),
            installation_id=_uuid(installation_id, "installation_id"),
            machine_label=_safe_text(machine_label, "machine_label", 160),
            runtime_platform=runtime_platform,
            runtime_version=_safe_text(runtime_version, "runtime_version", 64),
            protocol_version=protocol_version,
            capabilities=_capabilities(capabilities),
            now=self._clock(),
        )
        return RedeemedBinding(binding=binding, binding_credential=credential)

    def authenticate_binding(self, *, credential: str) -> AuthenticatedBinding:
        return self._store.authenticate_binding(credential_hash=_secret_hash(credential))

    def enqueue_server_frame(
        self,
        *,
        binding_public_id: str,
        message_id: str,
        frame_kind: str,
        serialized_frame: bytes,
    ) -> ServerOutboxFrame:
        if frame_kind not in {"diagnostic_request", "revoke_notice"}:
            raise InvalidLocalRuntimeInputError("server frame kind is unsupported")
        payload = bytes(serialized_frame)
        if not payload or len(payload) > MAX_CONTROL_FRAME_BYTES:
            raise InvalidLocalRuntimeInputError("server frame size is invalid")
        return self._store.enqueue_server_frame(
            binding_public_id=str(binding_public_id),
            message_id=_uuid(message_id, "message_id"),
            frame_kind=frame_kind,
            serialized_frame=payload,
            now=self._clock(),
        )

    def acknowledge_server_sequence(
        self,
        *,
        binding_public_id: str,
        acknowledged_sequence: int,
        acknowledged_message_id: str,
    ) -> int:
        if acknowledged_sequence < 0:
            raise ServerCursorError("server acknowledgement cannot be negative")
        return self._store.acknowledge_server_sequence(
            binding_public_id=str(binding_public_id),
            acknowledged_sequence=int(acknowledged_sequence),
            acknowledged_message_id=_uuid(
                acknowledged_message_id,
                "acknowledged_message_id",
            ),
            now=self._clock(),
        )

    def list_unacknowledged_server_frames(
        self, *, binding_public_id: str, after_sequence: int
    ) -> tuple[ServerOutboxFrame, ...]:
        if after_sequence < 0:
            raise ServerCursorError("server replay cursor cannot be negative")
        return self._store.list_unacknowledged_server_frames(
            binding_public_id=str(binding_public_id),
            after_sequence=int(after_sequence),
        )

    def list_bindings(
        self, *, organization_id: str, project_id: str
    ) -> tuple[BindingView, ...]:
        return self._store.list_bindings(
            organization_id=_uuid(organization_id, "organization_id"),
            project_id=_uuid(project_id, "project_id"),
        )

    def revoke_binding(
        self,
        *,
        organization_id: str,
        project_id: str,
        binding_public_id: str,
        actor_user_id: str,
        reason: str,
    ) -> BindingView:
        return self._store.revoke_binding(
            organization_id=_uuid(organization_id, "organization_id"),
            project_id=_uuid(project_id, "project_id"),
            binding_public_id=str(binding_public_id),
            actor_user_id=_uuid(actor_user_id, "actor_user_id"),
            reason=_safe_text(reason, "reason", 400),
            now=self._clock(),
        )

    def accept_client_frame(
        self,
        *,
        binding_public_id: str,
        organization_id: str,
        project_id: str,
        message_id: str,
        sequence: int,
        acknowledged_server_message_id: str | None = None,
        acknowledged_server_sequence: int | None = None,
        apply_effect=None,
    ) -> ClientFrameAcceptance:
        if sequence <= 0:
            raise OutOfOrderClientFrameError("client sequence must be positive")
        has_acknowledged_id = acknowledged_server_message_id is not None
        has_acknowledged_sequence = acknowledged_server_sequence is not None
        if has_acknowledged_id != has_acknowledged_sequence:
            raise ServerCursorError(
                "server acknowledgement requires both message ID and sequence"
            )
        normalized_acknowledged_id = (
            _uuid(
                str(acknowledged_server_message_id),
                "acknowledged_server_message_id",
            )
            if has_acknowledged_id
            else None
        )
        if acknowledged_server_sequence is not None and acknowledged_server_sequence <= 0:
            raise ServerCursorError("server acknowledgement must be positive")
        return self._store.accept_client_frame(
            binding_public_id=str(binding_public_id),
            organization_id=_uuid(organization_id, "organization_id"),
            project_id=_uuid(project_id, "project_id"),
            message_id=_uuid(message_id, "message_id"),
            sequence=int(sequence),
            acknowledged_server_message_id=normalized_acknowledged_id,
            acknowledged_server_sequence=(
                int(acknowledged_server_sequence)
                if acknowledged_server_sequence is not None
                else None
            ),
            apply_effect=apply_effect,
            now=self._clock(),
        )

    def get_binding(
        self,
        *,
        organization_id: str,
        project_id: str,
        binding_public_id: str,
    ) -> BindingView | None:
        return self._store.get_binding(
            organization_id=_uuid(organization_id, "organization_id"),
            project_id=_uuid(project_id, "project_id"),
            binding_public_id=str(binding_public_id),
        )

    def mark_connected(self, *, binding_public_id: str) -> None:
        self._store.mark_connected(binding_public_id=binding_public_id, now=self._clock())

    def mark_seen(self, *, binding_public_id: str) -> None:
        self._store.mark_seen(binding_public_id=binding_public_id, now=self._clock())

    def mark_disconnected(self, *, binding_public_id: str) -> None:
        self._store.mark_disconnected(binding_public_id=binding_public_id, now=self._clock())
