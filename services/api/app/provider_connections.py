"""Canonical organization provider-connection domain service."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
import secrets
import threading
from typing import Callable, Mapping, Protocol
import re

from app.provider_credentials import (
    CredentialBinding,
    CredentialConfigurationError,
    CredentialCrypto,
    CredentialEnvelope,
)
from app.schemas.provider_catalog import CredentialSchemaDescriptor
from app.schemas.provider_connections import (
    ProviderConnectionCreate,
    ProviderConnectionPatch,
    ProviderCredentialReplace,
)


class ProviderConnectionUnavailableError(LookupError):
    pass


class ProviderConnectionConflictError(RuntimeError):
    pass


class ProviderConnectionInUseError(RuntimeError):
    pass


class ProviderConnectionVersionError(RuntimeError):
    def __init__(self, current_version: int | None):
        super().__init__("provider connection version is stale")
        self.current_version = current_version


def _now() -> datetime:
    return datetime.now(UTC)


_SAFE_ERROR_CODE = re.compile(r"^[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?$")


@dataclass(frozen=True, slots=True)
class AuthMethodFacts:
    auth_method_id: str
    connection_kinds: frozenset[str]
    credential_schema: CredentialSchemaDescriptor | None


@dataclass(frozen=True, slots=True)
class ProviderConnectionCatalogFacts:
    provider_id: str
    capabilities: frozenset[str]
    connection_kinds: frozenset[str]
    auth_methods: Mapping[str, AuthMethodFacts]
    endpoint_profile_ids: frozenset[str]
    runtime_profile_ids: frozenset[str]


@dataclass(frozen=True, slots=True, repr=False)
class ProviderConnection:
    internal_id: int | None
    public_id: str
    organization_id: str
    label: str
    provider_id: str
    connection_kind: str
    auth_method_id: str
    capabilities: frozenset[str]
    endpoint_profile_id: str | None
    runtime_profile_id: str | None
    enabled: bool
    status: str
    last_error_code: str | None
    credential_expires_at: datetime | None
    version: int
    created_by_user_id: str
    updated_by_user_id: str
    created_at: datetime
    updated_at: datetime
    secret_present: bool

    def safe_dict(self) -> dict[str, object]:
        return {
            "public_id": self.public_id,
            "organization_id": self.organization_id,
            "label": self.label,
            "provider_id": self.provider_id,
            "connection_kind": self.connection_kind,
            "auth_method_id": self.auth_method_id,
            "capabilities": sorted(self.capabilities),
            "endpoint_profile_id": self.endpoint_profile_id,
            "runtime_profile_id": self.runtime_profile_id,
            "enabled": self.enabled,
            "status": self.status,
            "last_error_code": self.last_error_code,
            "credential_expires_at": (
                self.credential_expires_at.isoformat() if self.credential_expires_at else None
            ),
            "version": self.version,
            "secret_present": self.secret_present,
        }

    def __repr__(self) -> str:
        return (
            "<ProviderConnection "
            f"public_id={self.public_id!r} provider_id={self.provider_id!r} "
            f"status={self.status!r} version={self.version} secret=redacted>"
        )


@dataclass(frozen=True, slots=True, repr=False)
class StoredConnectionSecret:
    organization_id: str
    connection_public_id: str
    envelope: CredentialEnvelope
    created_by_user_id: str
    rotated_by_user_id: str
    created_at: datetime
    rotated_at: datetime

    def __repr__(self) -> str:
        return (
            "<StoredConnectionSecret "
            f"connection_public_id={self.connection_public_id!r} envelope=redacted>"
        )


class ProviderConnectionStore(Protocol):
    def list(self, organization_id: str) -> tuple[ProviderConnection, ...]: ...

    def get(self, organization_id: str, public_id: str) -> ProviderConnection | None: ...

    def create(self, connection: ProviderConnection) -> ProviderConnection: ...

    def compare_and_set(
        self,
        connection: ProviderConnection,
        *,
        expected_version: int,
    ) -> ProviderConnection: ...

    def replace_secret(
        self,
        connection: ProviderConnection,
        secret: StoredConnectionSecret,
        *,
        expected_version: int,
    ) -> ProviderConnection: ...

    def load_secret_envelope(
        self,
        organization_id: str,
        public_id: str,
    ) -> StoredConnectionSecret | None: ...

    def rotate_secret(
        self,
        organization_id: str,
        public_id: str,
        secret: StoredConnectionSecret,
        *,
        expected_envelope_version: int,
    ) -> CredentialEnvelope: ...

    def revoke_secret(
        self,
        connection: ProviderConnection,
        *,
        expected_version: int,
    ) -> ProviderConnection: ...

    def delete(
        self,
        organization_id: str,
        public_id: str,
        *,
        expected_version: int,
    ) -> None: ...


class InMemoryProviderConnectionStore:
    """Deterministic fixture store. Production authority is SQLAlchemy."""

    def __init__(self) -> None:
        self._connections: dict[tuple[str, str], ProviderConnection] = {}
        self._secrets: dict[tuple[str, str], StoredConnectionSecret] = {}
        self._lock = threading.RLock()
        self._next_id = 1

    def list(self, organization_id: str) -> tuple[ProviderConnection, ...]:
        with self._lock:
            return tuple(
                sorted(
                    (
                        connection
                        for (connection_org, _), connection in self._connections.items()
                        if connection_org == organization_id
                    ),
                    key=lambda connection: (connection.label.casefold(), connection.public_id),
                )
            )

    def get(self, organization_id: str, public_id: str) -> ProviderConnection | None:
        with self._lock:
            return self._connections.get((organization_id, public_id))

    def create(self, connection: ProviderConnection) -> ProviderConnection:
        with self._lock:
            if any(
                org == connection.organization_id
                and existing.label.casefold() == connection.label.casefold()
                for (org, _), existing in self._connections.items()
            ):
                raise ProviderConnectionConflictError("provider connection label already exists")
            stored = replace(connection, internal_id=self._next_id)
            self._next_id += 1
            self._connections[(stored.organization_id, stored.public_id)] = stored
            return stored

    def compare_and_set(
        self,
        connection: ProviderConnection,
        *,
        expected_version: int,
    ) -> ProviderConnection:
        key = (connection.organization_id, connection.public_id)
        with self._lock:
            current = self._connections.get(key)
            if current is None or current.version != expected_version:
                raise ProviderConnectionVersionError(current.version if current else None)
            if any(
                org == connection.organization_id
                and public_id != connection.public_id
                and existing.label.casefold() == connection.label.casefold()
                for (org, public_id), existing in self._connections.items()
            ):
                raise ProviderConnectionConflictError("provider connection label already exists")
            self._connections[key] = connection
            return connection

    def replace_secret(
        self,
        connection: ProviderConnection,
        secret: StoredConnectionSecret,
        *,
        expected_version: int,
    ) -> ProviderConnection:
        with self._lock:
            updated = self.compare_and_set(connection, expected_version=expected_version)
            self._secrets[(connection.organization_id, connection.public_id)] = secret
            return updated

    def load_secret_envelope(
        self,
        organization_id: str,
        public_id: str,
    ) -> StoredConnectionSecret | None:
        with self._lock:
            return self._secrets.get((organization_id, public_id))

    def rotate_secret(
        self,
        organization_id: str,
        public_id: str,
        secret: StoredConnectionSecret,
        *,
        expected_envelope_version: int,
    ) -> CredentialEnvelope:
        key = (organization_id, public_id)
        with self._lock:
            current = self._secrets.get(key)
            if current is None or current.envelope.version != expected_envelope_version:
                raise ProviderConnectionVersionError(
                    current.envelope.version if current is not None else None
                )
            self._secrets[key] = secret
            return secret.envelope

    def revoke_secret(
        self,
        connection: ProviderConnection,
        *,
        expected_version: int,
    ) -> ProviderConnection:
        with self._lock:
            updated = self.compare_and_set(connection, expected_version=expected_version)
            self._secrets.pop((connection.organization_id, connection.public_id), None)
            return updated

    def delete(
        self,
        organization_id: str,
        public_id: str,
        *,
        expected_version: int,
    ) -> None:
        key = (organization_id, public_id)
        with self._lock:
            current = self._connections.get(key)
            if current is None or current.version != expected_version:
                raise ProviderConnectionVersionError(current.version if current else None)
            self._secrets.pop(key, None)
            del self._connections[key]


class ProviderConnectionService:
    def __init__(
        self,
        store: ProviderConnectionStore,
        *,
        lookup_provider: Callable[[str], ProviderConnectionCatalogFacts | None],
        crypto: CredentialCrypto | None,
    ) -> None:
        self._store = store
        self._lookup_provider = lookup_provider
        self._crypto = crypto

    def list(self, *, organization_id: str) -> tuple[ProviderConnection, ...]:
        return self._store.list(organization_id)

    def get(self, *, organization_id: str, public_id: str) -> ProviderConnection | None:
        return self._store.get(organization_id, public_id)

    def create(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        actor_role: str,
        request: ProviderConnectionCreate,
    ) -> ProviderConnection:
        self._require_owner(actor_role)
        facts, _auth = self._validate_create(request)
        now = _now()
        connection = ProviderConnection(
            internal_id=None,
            public_id=f"pc_{secrets.token_hex(16)}",
            organization_id=organization_id,
            label=request.label,
            provider_id=facts.provider_id,
            connection_kind=request.connection_kind,
            auth_method_id=request.auth_method_id,
            capabilities=frozenset(request.capabilities),
            endpoint_profile_id=request.endpoint_profile_id,
            runtime_profile_id=request.runtime_profile_id,
            enabled=request.enabled,
            status="disconnected",
            last_error_code=None,
            credential_expires_at=None,
            version=1,
            created_by_user_id=actor_user_id,
            updated_by_user_id=actor_user_id,
            created_at=now,
            updated_at=now,
            secret_present=False,
        )
        stored = self._store.create(connection)
        self._record_connection_change(stored, phase="created")
        return stored

    def patch(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        actor_role: str,
        public_id: str,
        request: ProviderConnectionPatch,
    ) -> ProviderConnection:
        self._require_owner(actor_role)
        current = self._required(organization_id, public_id)
        if current.version != request.expected_version:
            raise ProviderConnectionVersionError(current.version)
        capabilities = (
            frozenset(request.capabilities)
            if request.capabilities is not None
            else current.capabilities
        )
        endpoint_profile = (
            request.endpoint_profile_id
            if "endpoint_profile_id" in request.model_fields_set
            else current.endpoint_profile_id
        )
        runtime_profile = (
            request.runtime_profile_id
            if "runtime_profile_id" in request.model_fields_set
            else current.runtime_profile_id
        )
        candidate = ProviderConnectionCreate(
            label=request.label if request.label is not None else current.label,
            provider_id=current.provider_id,
            connection_kind=current.connection_kind,  # type: ignore[arg-type]
            auth_method_id=current.auth_method_id,
            capabilities=sorted(capabilities),  # type: ignore[arg-type]
            endpoint_profile_id=endpoint_profile,
            runtime_profile_id=runtime_profile,
            enabled=request.enabled if request.enabled is not None else current.enabled,
        )
        self._validate_create(candidate)
        updated = replace(
            current,
            label=candidate.label,
            capabilities=frozenset(candidate.capabilities),
            endpoint_profile_id=candidate.endpoint_profile_id,
            runtime_profile_id=candidate.runtime_profile_id,
            enabled=candidate.enabled,
            status=(
                "disconnected"
                if current.status not in {"needs_migration", "revoked"}
                else current.status
            ),
            last_error_code=None,
            version=current.version + 1,
            updated_by_user_id=actor_user_id,
            updated_at=_now(),
        )
        stored = self._store.compare_and_set(
            updated,
            expected_version=request.expected_version,
        )
        self._record_connection_change(stored, phase="patched")
        return stored

    def replace_credential(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        actor_role: str,
        public_id: str,
        request: ProviderCredentialReplace,
    ) -> ProviderConnection:
        self._require_owner(actor_role)
        current = self._required(organization_id, public_id)
        if current.version != request.expected_version:
            raise ProviderConnectionVersionError(current.version)
        facts = self._lookup_provider(current.provider_id)
        auth = facts.auth_methods.get(current.auth_method_id) if facts else None
        if (
            current.connection_kind not in {"api", "gateway"}
            or auth is None
            or auth.credential_schema is None
        ):
            raise ProviderConnectionUnavailableError("connection does not accept credentials")
        schema = auth.credential_schema
        if (
            request.credential_schema_id != schema.schema_id
            or request.credential_schema_version != schema.version
        ):
            raise ProviderConnectionUnavailableError("credential schema is unavailable")
        if self._crypto is None:
            raise CredentialConfigurationError("provider credential keyring is not configured")
        next_version = current.version + 1
        binding = self._credential_binding(current, schema, connection_version=next_version)
        prior = self._store.load_secret_envelope(organization_id, public_id)
        envelope = self._crypto.encrypt(
            binding,
            schema,
            request.fields,
            envelope_version=(prior.envelope.version + 1 if prior else 1),
        )
        now = _now()
        stored = StoredConnectionSecret(
            organization_id=organization_id,
            connection_public_id=public_id,
            envelope=envelope,
            created_by_user_id=(prior.created_by_user_id if prior else actor_user_id),
            rotated_by_user_id=actor_user_id,
            created_at=(prior.created_at if prior else now),
            rotated_at=now,
        )
        updated = replace(
            current,
            secret_present=True,
            status="disconnected",
            last_error_code=None,
            version=next_version,
            updated_by_user_id=actor_user_id,
            updated_at=now,
        )
        stored_connection = self._store.replace_secret(
            updated,
            stored,
            expected_version=request.expected_version,
        )
        self._record_connection_change(stored_connection, phase="credential_replaced")
        self._record_credential_rotated(stored_connection, phase="credential_replaced")
        return stored_connection

    def revoke_credential(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        actor_role: str,
        public_id: str,
        expected_version: int,
    ) -> ProviderConnection:
        self._require_owner(actor_role)
        current = self._required(organization_id, public_id)
        if current.version != expected_version:
            raise ProviderConnectionVersionError(current.version)
        updated = replace(
            current,
            status="disconnected",
            last_error_code=None,
            version=current.version + 1,
            updated_by_user_id=actor_user_id,
            updated_at=_now(),
            secret_present=False,
        )
        stored = self._store.revoke_secret(updated, expected_version=expected_version)
        self._record_connection_change(stored, phase="credential_revoked")
        return stored

    def record_connectivity_check(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        actor_role: str,
        public_id: str,
        expected_version: int,
        passed: bool,
        safe_error_code: str | None,
    ) -> ProviderConnection:
        """Persist only the bounded outcome of one server-owned connection check.

        Credential persistence is deliberately not enough to call a connection
        connected.  The explicit action runner invokes this method only after a
        finite provider/runtime probe.  Repeating a successful check against an
        already-connected unchanged revision is a no-op so stricter exact-target
        evidence can be appended without invalidating prior runtime evidence.
        """

        self._require_owner(actor_role)
        if passed != (safe_error_code is None):
            raise ValueError("connection check result and error code disagree")
        if safe_error_code is not None and (
            len(safe_error_code) > 120 or _SAFE_ERROR_CODE.fullmatch(safe_error_code) is None
        ):
            raise ValueError("connection check error code is invalid")
        current = self._required(organization_id, public_id)
        if current.version != expected_version:
            raise ProviderConnectionVersionError(current.version)
        if not current.enabled:
            raise ProviderConnectionUnavailableError("provider connection is disabled")
        if current.connection_kind in {"api", "gateway"} and not current.secret_present:
            raise ProviderConnectionUnavailableError("provider credential is unavailable")

        next_status = "connected" if passed else "error"
        if current.status == next_status and current.last_error_code == safe_error_code:
            return current
        updated = replace(
            current,
            status=next_status,
            last_error_code=safe_error_code,
            version=current.version + 1,
            updated_by_user_id=actor_user_id,
            updated_at=_now(),
        )
        stored = self._store.compare_and_set(updated, expected_version=expected_version)
        self._record_connection_change(
            stored,
            phase="connected" if passed else "connectivity_error",
        )
        return stored

    def record_disconnected(
        self,
        *,
        organization_id: str,
        actor_user_id: str,
        actor_role: str,
        public_id: str,
        expected_version: int,
    ) -> ProviderConnection:
        """Persist an explicit owned-runtime logout without inventing an error."""

        self._require_owner(actor_role)
        current = self._required(organization_id, public_id)
        if current.version != expected_version:
            raise ProviderConnectionVersionError(current.version)
        if current.status == "disconnected" and current.last_error_code is None:
            return current
        updated = replace(
            current,
            status="disconnected",
            last_error_code=None,
            version=current.version + 1,
            updated_by_user_id=actor_user_id,
            updated_at=_now(),
        )
        stored = self._store.compare_and_set(updated, expected_version=expected_version)
        self._record_connection_change(stored, phase="disconnected")
        return stored

    def delete(
        self,
        *,
        organization_id: str,
        actor_role: str,
        public_id: str,
        expected_version: int,
    ) -> None:
        self._require_owner(actor_role)
        current = self._required(organization_id, public_id)
        self._store.delete(
            organization_id,
            public_id,
            expected_version=expected_version,
        )
        self._record_connection_change(current, phase="deleted")

    def rotate_credential_envelope(
        self,
        *,
        organization_id: str,
        public_id: str,
        expected_envelope_version: int,
        target_key_version: str | None = None,
    ) -> CredentialEnvelope:
        current = self._required(organization_id, public_id)
        stored = self._store.load_secret_envelope(organization_id, public_id)
        facts = self._lookup_provider(current.provider_id)
        auth = facts.auth_methods.get(current.auth_method_id) if facts else None
        if stored is None or auth is None or auth.credential_schema is None:
            raise ProviderConnectionUnavailableError("connection credential is unavailable")
        schema = auth.credential_schema
        if self._crypto is None:
            raise CredentialConfigurationError("provider credential keyring is not configured")
        binding = self._credential_binding(current, schema, connection_version=current.version)
        envelope = self._crypto.rewrap(
            binding,
            schema,
            stored.envelope,
            target_key_version=target_key_version,
        )
        rotated = replace(stored, envelope=envelope, rotated_at=_now())
        rotated_envelope = self._store.rotate_secret(
            organization_id,
            public_id,
            rotated,
            expected_envelope_version=expected_envelope_version,
        )
        self._record_credential_rotated(current, phase="envelope_rewrapped")
        return rotated_envelope

    @staticmethod
    def _record_connection_change(connection: ProviderConnection, *, phase: str) -> None:
        from app.provider_observability import emit_provider_record

        emit_provider_record(
            "provider.connection.changed",
            {
                "provider.provider_id": connection.provider_id,
                "provider.connection_kind": connection.connection_kind,
                "provider.phase": phase,
                "provider.result": "ok",
                "provider.enabled": connection.enabled,
                "provider.connection_revision_present": True,
                "provider.count": len(connection.capabilities),
            },
        )

    @staticmethod
    def _record_credential_rotated(connection: ProviderConnection, *, phase: str) -> None:
        from app.provider_observability import emit_provider_record

        emit_provider_record(
            "provider.credential.rotated",
            {
                "provider.provider_id": connection.provider_id,
                "provider.connection_kind": connection.connection_kind,
                "provider.phase": phase,
                "provider.result": "ok",
                "provider.connection_revision_present": True,
            },
        )

    def _validate_create(
        self,
        request: ProviderConnectionCreate,
    ) -> tuple[ProviderConnectionCatalogFacts, AuthMethodFacts]:
        if len(request.provider_id) > 80:
            raise ProviderConnectionUnavailableError("provider id exceeds compatibility boundary")
        facts = self._lookup_provider(request.provider_id)
        if facts is None:
            raise ProviderConnectionUnavailableError("provider is unavailable")
        if request.connection_kind not in facts.connection_kinds:
            raise ProviderConnectionUnavailableError("connection kind is unavailable")
        auth = facts.auth_methods.get(request.auth_method_id)
        if auth is None or request.connection_kind not in auth.connection_kinds:
            raise ProviderConnectionUnavailableError("authentication method is unavailable")
        if not set(request.capabilities).issubset(facts.capabilities):
            raise ProviderConnectionUnavailableError("connection capability is unavailable")
        if (
            request.endpoint_profile_id is not None
            and request.endpoint_profile_id not in facts.endpoint_profile_ids
        ):
            raise ProviderConnectionUnavailableError("endpoint profile is unavailable")
        if (
            request.runtime_profile_id is not None
            and request.runtime_profile_id not in facts.runtime_profile_ids
        ):
            raise ProviderConnectionUnavailableError("runtime profile is unavailable")
        if request.connection_kind in {"api", "gateway"} and auth.credential_schema is None:
            raise ProviderConnectionUnavailableError("credential schema is unavailable")
        if (
            request.connection_kind in {"subscription_runtime", "local_runtime"}
            and auth.credential_schema
        ):
            raise ProviderConnectionUnavailableError(
                "runtime connection cannot own a credential envelope"
            )
        return facts, auth

    @staticmethod
    def _require_owner(actor_role: str) -> None:
        if actor_role != "owner":
            raise ProviderConnectionUnavailableError("provider connection is unavailable")

    def _required(self, organization_id: str, public_id: str) -> ProviderConnection:
        connection = self._store.get(organization_id, public_id)
        if connection is None:
            raise ProviderConnectionUnavailableError("provider connection is unavailable")
        return connection

    @staticmethod
    def _credential_binding(
        connection: ProviderConnection,
        schema: CredentialSchemaDescriptor,
        *,
        connection_version: int,
    ) -> CredentialBinding:
        return CredentialBinding(
            connection_public_id=connection.public_id,
            organization_id=connection.organization_id,
            provider_id=connection.provider_id,
            auth_method_id=connection.auth_method_id,
            credential_schema_id=schema.schema_id,
            credential_schema_version=schema.version,
            connection_version=connection_version,
            capability=sorted(connection.capabilities)[0],
            adapter_id="credential-envelope",
        )
