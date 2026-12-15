"""Postgres authority for provider connections, evidence, policy, and actions."""

from __future__ import annotations

from datetime import UTC, datetime
import threading
import uuid
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    Uuid,
    delete,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.provider_actions import (
    ACTIVE_STATUSES,
    ActionVersionError,
    ActiveProviderActionError,
    ProviderActionNotFoundError,
    ProviderConnectionAction,
    ProviderConnectionActionEvent,
)
from app.provider_connections import (
    ProviderConnection,
    ProviderConnectionConflictError,
    ProviderConnectionInUseError,
    ProviderConnectionVersionError,
    StoredConnectionSecret,
)
from app.provider_credentials import CredentialEnvelope
from app.provider_target_policies import (
    CatalogTargetPolicy,
    TargetPolicyVersionError,
)
from app.provider_verification import ProviderVerification
from app.schemas.provider_connections import CatalogTarget
from app.stores.base import Base


_JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")
_TARGET_ADAPTER = TypeAdapter(CatalogTarget)


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _dt_from_float(value: float) -> datetime:
    return datetime.fromtimestamp(value, UTC)


def _float_from_dt(value: datetime) -> float:
    return value.timestamp()


class ProviderConnectionRecord(Base):
    __tablename__ = "model_providers"
    __table_args__ = (
        UniqueConstraint("name", name="uq_model_providers_name"),
        CheckConstraint(
            "connection_kind IN ('api', 'subscription_runtime', 'gateway', 'local_runtime')",
            name="ck_model_providers_connection_kind",
        ),
        CheckConstraint(
            "status IN ('needs_migration', 'disconnected', 'connected', 'revoked', 'disabled', 'error')",
            name="ck_model_providers_status",
        ),
        CheckConstraint("version > 0", name="ck_model_providers_version"),
        CheckConstraint(
            "((connection_kind IN ('subscription_runtime', 'local_runtime') "
            "AND runtime_profile_id IS NOT NULL AND endpoint_profile_id IS NULL) OR "
            "(connection_kind IN ('api', 'gateway') AND runtime_profile_id IS NULL))",
            name="ck_model_providers_profile_shape",
        ),
        Index("uq_model_providers_public_id", "public_id", unique=True),
        Index(
            "uq_model_providers_org_label_ci",
            "organization_id",
            func.lower(text("label")),
            unique=True,
        ),
        Index("ix_model_providers_org_enabled", "organization_id", "enabled"),
        Index("ix_model_providers_org_provider", "organization_id", "provider_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    uid: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(80), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    base_url: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    api_key_env: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(120), nullable=False)

    public_id: Mapped[str] = mapped_column(String(64), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False
    )
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    provider_id: Mapped[str] = mapped_column(String(120), nullable=False)
    connection_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    auth_method_id: Mapped[str] = mapped_column(String(120), nullable=False)
    endpoint_profile_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    runtime_profile_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    credential_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )


class ProviderConnectionCapabilityRecord(Base):
    __tablename__ = "provider_connection_capabilities"
    __table_args__ = (
        CheckConstraint(
            "capability IN ('llm', 'stt', 'tts')",
            name="ck_provider_connection_capabilities_value",
        ),
        Index(
            "ix_provider_connection_capabilities_capability",
            "capability",
            "connection_id",
        ),
    )

    connection_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("model_providers.id", ondelete="CASCADE"),
        primary_key=True,
    )
    capability: Mapped[str] = mapped_column(String(16), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class ProviderConnectionSecretRecord(Base):
    __tablename__ = "provider_connection_secrets"
    __table_args__ = (
        CheckConstraint("algorithm = 'AES-256-GCM'", name="ck_provider_secrets_algorithm"),
        CheckConstraint("octet_length(nonce) = 12", name="ck_provider_secrets_nonce_length"),
        CheckConstraint(
            "octet_length(ciphertext) BETWEEN 17 AND 65536",
            name="ck_provider_secrets_ciphertext_length",
        ),
        CheckConstraint(
            "credential_schema_version > 0 AND version > 0",
            name="ck_provider_secrets_versions",
        ),
    )

    connection_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("model_providers.id", ondelete="CASCADE"),
        primary_key=True,
    )
    credential_schema_id: Mapped[str] = mapped_column(String(120), nullable=False)
    credential_schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    algorithm: Mapped[str] = mapped_column(String(32), nullable=False)
    key_version: Mapped[str] = mapped_column(String(64), nullable=False)
    nonce: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    rotated_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    rotated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProviderConnectionVerificationRecord(Base):
    __tablename__ = "provider_connection_verifications"
    __table_args__ = (
        UniqueConstraint("public_id", name="uq_provider_verifications_public_id"),
        CheckConstraint(
            "capability IN ('llm', 'stt', 'tts')",
            name="ck_provider_verifications_capability",
        ),
        CheckConstraint(
            "target_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_provider_verifications_target",
        ),
        CheckConstraint(
            "adapter_hash ~ '^[0-9a-f]{64}$'",
            name="ck_provider_verifications_adapter_hash",
        ),
        CheckConstraint(
            "verification_kind IN ('runtime', 'voice')",
            name="ck_provider_verifications_kind",
        ),
        CheckConstraint(
            "(passed AND safe_error_code IS NULL) OR (NOT passed AND safe_error_code IS NOT NULL)",
            name="ck_provider_verifications_result",
        ),
        Index(
            "ix_provider_verifications_connection_target_created",
            "connection_id",
            "capability",
            "target_fingerprint",
            text("created_at DESC"),
        ),
        Index("ix_provider_verifications_adapter", "adapter_id", "adapter_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(64), nullable=False)
    connection_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("model_providers.id", ondelete="RESTRICT"), nullable=False
    )
    connection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    capability: Mapped[str] = mapped_column(String(16), nullable=False)
    target_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    catalog_composition_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    descriptor_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    adapter_id: Mapped[str] = mapped_column(String(128), nullable=False)
    adapter_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    runtime_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    policy_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    verification_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    prerequisites: Mapped[dict[str, Any]] = mapped_column(_JSON_TYPE, nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(_JSON_TYPE, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    safe_error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    verifier_version: Mapped[str] = mapped_column(String(120), nullable=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CatalogTargetPolicyRecord(Base):
    __tablename__ = "organization_catalog_target_policies"
    __table_args__ = (
        CheckConstraint(
            "capability IN ('llm', 'stt', 'tts')",
            name="ck_catalog_target_policies_capability",
        ),
        CheckConstraint(
            "target_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_catalog_target_policies_target",
        ),
        CheckConstraint("version > 0", name="ck_catalog_target_policies_version"),
        Index(
            "ix_catalog_target_policies_org_capability_enabled",
            "organization_id",
            "capability",
            "enabled",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    target_fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    capability: Mapped[str] = mapped_column(String(16), nullable=False)
    target: Mapped[dict[str, Any]] = mapped_column(_JSON_TYPE, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    catalog_composition_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    component_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProviderConnectionActionRecord(Base):
    __tablename__ = "provider_connection_actions"
    __table_args__ = (
        UniqueConstraint("public_id", name="uq_provider_actions_public_id"),
        CheckConstraint(
            "action IN ('login', 'logout', 'verify')", name="ck_provider_actions_action"
        ),
        CheckConstraint(
            "status IN ('accepted', 'running', 'awaiting_user', 'succeeded', 'failed', 'cancelled')",
            name="ck_provider_actions_status",
        ),
        CheckConstraint(
            "accepted_connection_version > 0 AND version > 0",
            name="ck_provider_actions_versions",
        ),
        CheckConstraint(
            "((action = 'verify' AND capability IS NOT NULL AND target IS NOT NULL "
            "AND target_fingerprint IS NOT NULL AND verification_kind IN ('runtime', 'voice')) OR "
            "(action IN ('login', 'logout') AND capability IS NULL AND target IS NULL "
            "AND target_fingerprint IS NULL AND verification_kind IS NULL))",
            name="ck_provider_actions_shape",
        ),
        Index("ix_provider_actions_org_created", "organization_id", text("created_at DESC")),
        Index(
            "uq_provider_actions_active_connection",
            "connection_id",
            unique=True,
            postgresql_where=text("status IN ('accepted', 'running', 'awaiting_user')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True)
    public_id: Mapped[str] = mapped_column(String(64), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    connection_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("model_providers.id", ondelete="RESTRICT"), nullable=False
    )
    accepted_connection_version: Mapped[int] = mapped_column(Integer, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    capability: Mapped[str | None] = mapped_column(String(16), nullable=True)
    target: Mapped[dict[str, Any] | None] = mapped_column(_JSON_TYPE, nullable=True)
    target_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verification_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    runtime_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    policy_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProviderConnectionActionEventRecord(Base):
    __tablename__ = "provider_connection_action_events"
    __table_args__ = (
        CheckConstraint(
            "sequence > 0 AND action_version > 0",
            name="ck_provider_action_events_versions",
        ),
        CheckConstraint(
            "event_type IN ('accepted', 'started', 'awaiting_user', 'progress', "
            "'cancel_requested', 'succeeded', 'failed', 'cancelled')",
            name="ck_provider_action_events_type",
        ),
    )

    action_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("provider_connection_actions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    action_version: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(24), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(_JSON_TYPE, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class _StoreBase:
    def __init__(self, database_url: str | Engine):
        self._engine = (
            database_url
            if isinstance(database_url, Engine)
            else create_database_engine(normalize_database_url(database_url))
        )
        self._sessions = sessionmaker(
            bind=self._engine,
            autoflush=False,
            expire_on_commit=False,
            future=True,
        )
        self._lock = threading.RLock()

    def _session(self) -> Session:
        return self._sessions()


class SqlAlchemyProviderConnectionStore(_StoreBase):
    def list(self, organization_id: str) -> tuple[ProviderConnection, ...]:
        with self._lock, self._session() as session:
            rows = session.scalars(
                select(ProviderConnectionRecord)
                .where(ProviderConnectionRecord.organization_id == _uuid(organization_id))
                .order_by(
                    func.lower(ProviderConnectionRecord.label), ProviderConnectionRecord.public_id
                )
            ).all()
            return tuple(self._domain(session, row) for row in rows)

    def get(self, organization_id: str, public_id: str) -> ProviderConnection | None:
        with self._lock, self._session() as session:
            row = self._connection_row(session, organization_id, public_id)
            return self._domain(session, row) if row is not None else None

    def create(self, connection: ProviderConnection) -> ProviderConnection:
        legacy_uid = str(uuid.uuid4())
        row = ProviderConnectionRecord(
            uid=legacy_uid,
            name=connection.label,
            provider=connection.provider_id,
            model="",
            base_url="",
            api_key_env="",
            enabled=connection.enabled,
            created_at=_float_from_dt(connection.created_at),
            updated_at=_float_from_dt(connection.updated_at),
            created_by=connection.created_by_user_id,
            updated_by=connection.updated_by_user_id,
            public_id=connection.public_id,
            organization_id=_uuid(connection.organization_id),
            label=connection.label,
            provider_id=connection.provider_id,
            connection_kind=connection.connection_kind,
            auth_method_id=connection.auth_method_id,
            endpoint_profile_id=connection.endpoint_profile_id,
            runtime_profile_id=connection.runtime_profile_id,
            status=connection.status,
            last_error_code=connection.last_error_code,
            credential_expires_at=connection.credential_expires_at,
            version=connection.version,
            created_by_user_id=_uuid(connection.created_by_user_id),
            updated_by_user_id=_uuid(connection.updated_by_user_id),
        )
        with self._lock, self._session() as session:
            session.add(row)
            try:
                session.flush()
                for capability in sorted(connection.capabilities):
                    session.add(
                        ProviderConnectionCapabilityRecord(
                            connection_id=row.id,
                            capability=capability,
                            created_at=connection.created_at,
                        )
                    )
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise ProviderConnectionConflictError(
                    "provider connection label already exists"
                ) from error
            return self._domain(session, row)

    def compare_and_set(
        self,
        connection: ProviderConnection,
        *,
        expected_version: int,
    ) -> ProviderConnection:
        with self._lock, self._session() as session:
            row = self._connection_row(
                session,
                connection.organization_id,
                connection.public_id,
                for_update=True,
            )
            if row is None or row.version != expected_version:
                raise ProviderConnectionVersionError(row.version if row is not None else None)
            self._apply_connection(row, connection)
            session.execute(
                delete(ProviderConnectionCapabilityRecord).where(
                    ProviderConnectionCapabilityRecord.connection_id == row.id
                )
            )
            for capability in sorted(connection.capabilities):
                session.add(
                    ProviderConnectionCapabilityRecord(
                        connection_id=row.id,
                        capability=capability,
                        created_at=connection.updated_at,
                    )
                )
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise ProviderConnectionConflictError(
                    "provider connection label already exists"
                ) from error
            return self._domain(session, row)

    def replace_secret(
        self,
        connection: ProviderConnection,
        secret: StoredConnectionSecret,
        *,
        expected_version: int,
    ) -> ProviderConnection:
        with self._lock, self._session() as session:
            row = self._connection_row(
                session,
                connection.organization_id,
                connection.public_id,
                for_update=True,
            )
            if row is None or row.version != expected_version:
                raise ProviderConnectionVersionError(row.version if row is not None else None)
            self._apply_connection(row, connection)
            secret_row = session.get(ProviderConnectionSecretRecord, row.id)
            if secret_row is None:
                secret_row = ProviderConnectionSecretRecord(connection_id=row.id)
                session.add(secret_row)
            self._apply_secret(secret_row, secret)
            session.commit()
            return self._domain(session, row)

    def load_secret_envelope(
        self,
        organization_id: str,
        public_id: str,
    ) -> StoredConnectionSecret | None:
        with self._lock, self._session() as session:
            row = self._connection_row(session, organization_id, public_id)
            if row is None:
                return None
            secret = session.get(ProviderConnectionSecretRecord, row.id)
            return self._secret_domain(row, secret) if secret is not None else None

    def rotate_secret(
        self,
        organization_id: str,
        public_id: str,
        secret: StoredConnectionSecret,
        *,
        expected_envelope_version: int,
    ) -> CredentialEnvelope:
        with self._lock, self._session() as session:
            row = self._connection_row(session, organization_id, public_id, for_update=True)
            if row is None:
                raise ProviderConnectionVersionError(None)
            secret_row = session.scalar(
                select(ProviderConnectionSecretRecord)
                .where(ProviderConnectionSecretRecord.connection_id == row.id)
                .with_for_update()
            )
            if secret_row is None or secret_row.version != expected_envelope_version:
                raise ProviderConnectionVersionError(
                    secret_row.version if secret_row is not None else None
                )
            self._apply_secret(secret_row, secret)
            session.commit()
            return secret.envelope

    def revoke_secret(
        self,
        connection: ProviderConnection,
        *,
        expected_version: int,
    ) -> ProviderConnection:
        with self._lock, self._session() as session:
            row = self._connection_row(
                session,
                connection.organization_id,
                connection.public_id,
                for_update=True,
            )
            if row is None or row.version != expected_version:
                raise ProviderConnectionVersionError(row.version if row is not None else None)
            self._apply_connection(row, connection)
            session.execute(
                delete(ProviderConnectionSecretRecord).where(
                    ProviderConnectionSecretRecord.connection_id == row.id
                )
            )
            session.commit()
            return self._domain(session, row)

    def delete(
        self,
        organization_id: str,
        public_id: str,
        *,
        expected_version: int,
    ) -> None:
        with self._lock, self._session() as session:
            row = self._connection_row(
                session,
                organization_id,
                public_id,
                for_update=True,
            )
            if row is None or row.version != expected_version:
                raise ProviderConnectionVersionError(row.version if row is not None else None)
            agent_reference = session.scalar(
                text(
                    "SELECT 1 FROM agent_definitions "
                    "WHERE organization_id = :organization_id "
                    "AND connection_id = :connection_public_id LIMIT 1"
                ),
                {
                    "organization_id": _uuid(organization_id),
                    "connection_public_id": public_id,
                },
            )
            if agent_reference is not None:
                raise ProviderConnectionInUseError(
                    "provider connection is still referenced"
                )
            session.delete(row)
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise ProviderConnectionInUseError(
                    "provider connection is still referenced"
                ) from error

    @staticmethod
    def _connection_row(
        session: Session,
        organization_id: str,
        public_id: str,
        *,
        for_update: bool = False,
    ) -> ProviderConnectionRecord | None:
        query = select(ProviderConnectionRecord).where(
            ProviderConnectionRecord.organization_id == _uuid(organization_id),
            ProviderConnectionRecord.public_id == public_id,
        )
        if for_update:
            query = query.with_for_update()
        return session.scalar(query)

    @staticmethod
    def _domain(session: Session, row: ProviderConnectionRecord) -> ProviderConnection:
        capabilities = frozenset(
            session.scalars(
                select(ProviderConnectionCapabilityRecord.capability).where(
                    ProviderConnectionCapabilityRecord.connection_id == row.id
                )
            ).all()
        )
        secret_present = (
            session.scalar(
                select(ProviderConnectionSecretRecord.connection_id).where(
                    ProviderConnectionSecretRecord.connection_id == row.id
                )
            )
            is not None
        )
        return ProviderConnection(
            internal_id=row.id,
            public_id=row.public_id,
            organization_id=str(row.organization_id),
            label=row.label,
            provider_id=row.provider_id,
            connection_kind=row.connection_kind,
            auth_method_id=row.auth_method_id,
            capabilities=capabilities,
            endpoint_profile_id=row.endpoint_profile_id,
            runtime_profile_id=row.runtime_profile_id,
            enabled=row.enabled,
            status=row.status,
            last_error_code=row.last_error_code,
            credential_expires_at=row.credential_expires_at,
            version=row.version,
            created_by_user_id=str(row.created_by_user_id),
            updated_by_user_id=str(row.updated_by_user_id),
            created_at=_dt_from_float(row.created_at),
            updated_at=_dt_from_float(row.updated_at),
            secret_present=secret_present,
        )

    @staticmethod
    def _apply_connection(row: ProviderConnectionRecord, connection: ProviderConnection) -> None:
        row.name = connection.label
        row.label = connection.label
        row.provider = connection.provider_id
        row.provider_id = connection.provider_id
        row.enabled = connection.enabled
        row.endpoint_profile_id = connection.endpoint_profile_id
        row.runtime_profile_id = connection.runtime_profile_id
        row.status = connection.status
        row.last_error_code = connection.last_error_code
        row.credential_expires_at = connection.credential_expires_at
        row.version = connection.version
        row.updated_by = connection.updated_by_user_id
        row.updated_by_user_id = _uuid(connection.updated_by_user_id)
        row.updated_at = _float_from_dt(connection.updated_at)

    @staticmethod
    def _apply_secret(
        row: ProviderConnectionSecretRecord,
        secret: StoredConnectionSecret,
    ) -> None:
        envelope = secret.envelope
        row.credential_schema_id = envelope.credential_schema_id
        row.credential_schema_version = envelope.credential_schema_version
        row.algorithm = envelope.algorithm
        row.key_version = envelope.key_version
        row.nonce = envelope.nonce
        row.ciphertext = envelope.ciphertext
        row.version = envelope.version
        row.created_by_user_id = _uuid(secret.created_by_user_id)
        row.rotated_by_user_id = _uuid(secret.rotated_by_user_id)
        row.created_at = secret.created_at
        row.rotated_at = secret.rotated_at

    @staticmethod
    def _secret_domain(
        connection: ProviderConnectionRecord,
        row: ProviderConnectionSecretRecord,
    ) -> StoredConnectionSecret:
        return StoredConnectionSecret(
            organization_id=str(connection.organization_id),
            connection_public_id=connection.public_id,
            envelope=CredentialEnvelope(
                algorithm=row.algorithm,
                key_version=row.key_version,
                nonce=bytes(row.nonce),
                ciphertext=bytes(row.ciphertext),
                credential_schema_id=row.credential_schema_id,
                credential_schema_version=row.credential_schema_version,
                version=row.version,
            ),
            created_by_user_id=str(row.created_by_user_id),
            rotated_by_user_id=str(row.rotated_by_user_id),
            created_at=row.created_at,
            rotated_at=row.rotated_at,
        )


class SqlAlchemyProviderVerificationStore(_StoreBase):
    def append(self, record: ProviderVerification) -> ProviderVerification:
        with self._lock, self._session() as session:
            connection = session.scalar(
                select(ProviderConnectionRecord).where(
                    ProviderConnectionRecord.public_id == record.connection_public_id,
                    ProviderConnectionRecord.organization_id == _uuid(record.organization_id),
                )
            )
            if connection is None:
                raise LookupError("provider connection is unavailable")
            row = ProviderConnectionVerificationRecord(
                id=uuid.uuid4(),
                public_id=record.public_id,
                connection_id=connection.id,
                connection_version=record.connection_version,
                capability=record.capability,
                target_fingerprint=record.target_fingerprint,
                catalog_composition_revision=record.catalog_composition_revision,
                descriptor_revision=record.descriptor_revision,
                adapter_id=record.adapter_id,
                adapter_hash=record.adapter_hash,
                runtime_revision=record.runtime_revision,
                policy_revision=record.policy_revision,
                verification_kind=record.verification_kind,
                prerequisites=dict(record.prerequisites),
                metrics=dict(record.metrics),
                passed=record.passed,
                safe_error_code=record.safe_error_code,
                verifier_version=record.verifier_version,
                actor_user_id=_uuid(record.actor_user_id),
                created_at=record.created_at,
            )
            session.add(row)
            session.commit()
            return record

    def get(self, public_id: str) -> ProviderVerification | None:
        with self._lock, self._session() as session:
            value = session.execute(
                select(ProviderConnectionVerificationRecord, ProviderConnectionRecord)
                .join(
                    ProviderConnectionRecord,
                    ProviderConnectionRecord.id
                    == ProviderConnectionVerificationRecord.connection_id,
                )
                .where(ProviderConnectionVerificationRecord.public_id == public_id)
            ).first()
            if value is None:
                return None
            verification, connection = value
            return self._verification_domain(verification, connection)

    def list_for_target(
        self,
        connection_public_id: str,
        target_fingerprint: str,
    ) -> tuple[ProviderVerification, ...]:
        with self._lock, self._session() as session:
            rows = session.execute(
                select(ProviderConnectionVerificationRecord, ProviderConnectionRecord)
                .join(
                    ProviderConnectionRecord,
                    ProviderConnectionRecord.id
                    == ProviderConnectionVerificationRecord.connection_id,
                )
                .where(
                    ProviderConnectionRecord.public_id == connection_public_id,
                    ProviderConnectionVerificationRecord.target_fingerprint == target_fingerprint,
                )
                .order_by(ProviderConnectionVerificationRecord.created_at)
            ).all()
            return tuple(
                self._verification_domain(verification, connection)
                for verification, connection in rows
            )

    def list_for_connection(
        self,
        connection_public_id: str,
    ) -> tuple[ProviderVerification, ...]:
        with self._lock, self._session() as session:
            rows = session.execute(
                select(ProviderConnectionVerificationRecord, ProviderConnectionRecord)
                .join(
                    ProviderConnectionRecord,
                    ProviderConnectionRecord.id
                    == ProviderConnectionVerificationRecord.connection_id,
                )
                .where(ProviderConnectionRecord.public_id == connection_public_id)
                .order_by(ProviderConnectionVerificationRecord.created_at)
            ).all()
            return tuple(
                self._verification_domain(verification, connection)
                for verification, connection in rows
            )

    @staticmethod
    def _verification_domain(
        row: ProviderConnectionVerificationRecord,
        connection: ProviderConnectionRecord,
    ) -> ProviderVerification:
        return ProviderVerification(
            public_id=row.public_id,
            organization_id=str(connection.organization_id),
            connection_public_id=connection.public_id,
            connection_version=row.connection_version,
            capability=row.capability,
            target_fingerprint=row.target_fingerprint,
            catalog_composition_revision=row.catalog_composition_revision,
            descriptor_revision=row.descriptor_revision,
            adapter_id=row.adapter_id,
            adapter_hash=row.adapter_hash,
            runtime_revision=row.runtime_revision,
            policy_revision=row.policy_revision,
            verification_kind=row.verification_kind,
            prerequisites=dict(row.prerequisites),
            metrics=dict(row.metrics),
            passed=row.passed,
            safe_error_code=row.safe_error_code,
            verifier_version=row.verifier_version,
            actor_user_id=str(row.actor_user_id),
            created_at=row.created_at,
        )


class SqlAlchemyProviderTargetPolicyStore(_StoreBase):
    def get(self, organization_id: str, fingerprint: str) -> CatalogTargetPolicy | None:
        with self._lock, self._session() as session:
            row = session.get(CatalogTargetPolicyRecord, (_uuid(organization_id), fingerprint))
            return self._policy_domain(row) if row is not None else None

    def list(self, organization_id: str) -> tuple[CatalogTargetPolicy, ...]:
        with self._lock, self._session() as session:
            rows = session.scalars(
                select(CatalogTargetPolicyRecord)
                .where(CatalogTargetPolicyRecord.organization_id == _uuid(organization_id))
                .order_by(
                    CatalogTargetPolicyRecord.capability,
                    CatalogTargetPolicyRecord.target_fingerprint,
                )
            ).all()
            return tuple(self._policy_domain(row) for row in rows)

    def compare_and_set(
        self,
        policy: CatalogTargetPolicy,
        *,
        expected_version: int,
    ) -> CatalogTargetPolicy:
        key = (_uuid(policy.organization_id), policy.target_fingerprint)
        with self._lock, self._session() as session:
            row = session.scalar(
                select(CatalogTargetPolicyRecord)
                .where(
                    CatalogTargetPolicyRecord.organization_id == key[0],
                    CatalogTargetPolicyRecord.target_fingerprint == key[1],
                )
                .with_for_update()
            )
            current_version = row.version if row is not None else 0
            if current_version != expected_version:
                raise TargetPolicyVersionError(row.version if row is not None else None)
            if row is None:
                row = CatalogTargetPolicyRecord(
                    organization_id=key[0],
                    target_fingerprint=key[1],
                    created_by_user_id=_uuid(policy.created_by_user_id),
                    created_at=policy.created_at,
                )
                session.add(row)
            row.capability = policy.capability
            row.target = policy.target.model_dump(mode="json", exclude_none=True)
            row.enabled = policy.enabled
            row.catalog_composition_revision = policy.composition_revision
            row.component_revision = policy.component_revision
            row.version = policy.version
            row.updated_by_user_id = _uuid(policy.updated_by_user_id)
            row.updated_at = policy.updated_at
            session.commit()
            return self._policy_domain(row)

    @staticmethod
    def _policy_domain(row: CatalogTargetPolicyRecord) -> CatalogTargetPolicy:
        return CatalogTargetPolicy(
            organization_id=str(row.organization_id),
            target=_TARGET_ADAPTER.validate_python(row.target),
            target_fingerprint=row.target_fingerprint,
            capability=row.capability,
            enabled=row.enabled,
            composition_revision=row.catalog_composition_revision,
            component_revision=row.component_revision,
            version=row.version,
            created_by_user_id=str(row.created_by_user_id),
            updated_by_user_id=str(row.updated_by_user_id),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


class SqlAlchemyProviderActionStore(_StoreBase):
    def create(self, action: ProviderConnectionAction) -> ProviderConnectionAction:
        with self._lock, self._session() as session:
            connection = session.scalar(
                select(ProviderConnectionRecord).where(
                    ProviderConnectionRecord.organization_id == _uuid(action.organization_id),
                    ProviderConnectionRecord.public_id == action.connection_public_id,
                )
            )
            if connection is None:
                raise ProviderActionNotFoundError("provider connection is unavailable")
            if connection.version != action.accepted_connection_version:
                raise ActionVersionError(connection.version)
            row = ProviderConnectionActionRecord(
                id=uuid.uuid4(),
                public_id=action.public_id,
                organization_id=_uuid(action.organization_id),
                connection_id=connection.id,
                accepted_connection_version=action.accepted_connection_version,
                version=action.version,
                action=action.action,
                capability=action.capability,
                target=(
                    action.target.model_dump(mode="json", exclude_none=True)
                    if action.target is not None
                    else None
                ),
                target_fingerprint=action.target_fingerprint,
                verification_kind=action.verification_kind,
                status=action.status,
                runtime_revision=action.runtime_revision,
                policy_revision=action.policy_revision,
                failure_code=action.failure_code,
                cancel_requested=action.cancel_requested,
                actor_user_id=_uuid(action.actor_user_id),
                created_at=action.created_at,
                updated_at=action.updated_at,
                started_at=action.started_at,
                finished_at=action.finished_at,
            )
            session.add(row)
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise ActiveProviderActionError(
                    "connection already has an active action"
                ) from error
            return action

    def get(self, organization_id: str, public_id: str) -> ProviderConnectionAction | None:
        with self._lock, self._session() as session:
            pair = session.execute(
                select(ProviderConnectionActionRecord, ProviderConnectionRecord)
                .join(
                    ProviderConnectionRecord,
                    ProviderConnectionRecord.id == ProviderConnectionActionRecord.connection_id,
                )
                .where(
                    ProviderConnectionActionRecord.organization_id == _uuid(organization_id),
                    ProviderConnectionActionRecord.public_id == public_id,
                )
            ).one_or_none()
            return self._action_domain(*pair) if pair is not None else None

    def transition(
        self,
        organization_id: str,
        action: ProviderConnectionAction,
        event: ProviderConnectionActionEvent,
        *,
        expected_version: int,
    ) -> ProviderConnectionActionEvent:
        with self._lock, self._session() as session:
            row = session.scalar(
                select(ProviderConnectionActionRecord)
                .where(
                    ProviderConnectionActionRecord.organization_id == _uuid(organization_id),
                    ProviderConnectionActionRecord.public_id == action.public_id,
                )
                .with_for_update()
            )
            if row is None or row.version != expected_version:
                raise ActionVersionError(row.version if row is not None else None)
            latest_sequence = (
                session.scalar(
                    select(func.max(ProviderConnectionActionEventRecord.sequence)).where(
                        ProviderConnectionActionEventRecord.action_id == row.id
                    )
                )
                or 0
            )
            if event.sequence != latest_sequence + 1:
                raise ActionVersionError(row.version)
            row.version = action.version
            row.status = action.status
            row.failure_code = action.failure_code
            row.cancel_requested = action.cancel_requested
            row.updated_at = action.updated_at
            row.started_at = action.started_at
            row.finished_at = action.finished_at
            session.add(
                ProviderConnectionActionEventRecord(
                    action_id=row.id,
                    sequence=event.sequence,
                    action_version=event.action_version,
                    event_type=event.event_type,
                    payload=dict(event.payload),
                    created_at=event.created_at,
                )
            )
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise ActionVersionError(row.version) from error
            return event

    def events_after(
        self,
        organization_id: str,
        action_public_id: str,
        after_sequence: int,
    ) -> tuple[ProviderConnectionActionEvent, ...]:
        with self._lock, self._session() as session:
            action = session.scalar(
                select(ProviderConnectionActionRecord).where(
                    ProviderConnectionActionRecord.organization_id == _uuid(organization_id),
                    ProviderConnectionActionRecord.public_id == action_public_id,
                )
            )
            if action is None:
                raise ProviderActionNotFoundError("provider action is unavailable")
            rows = session.scalars(
                select(ProviderConnectionActionEventRecord)
                .where(
                    ProviderConnectionActionEventRecord.action_id == action.id,
                    ProviderConnectionActionEventRecord.sequence > after_sequence,
                )
                .order_by(ProviderConnectionActionEventRecord.sequence)
            ).all()
            return tuple(
                ProviderConnectionActionEvent(
                    action_public_id=action_public_id,
                    sequence=row.sequence,
                    action_version=row.action_version,
                    event_type=row.event_type,
                    payload=dict(row.payload),
                    created_at=row.created_at,
                )
                for row in rows
            )

    def active(self) -> tuple[ProviderConnectionAction, ...]:
        with self._lock, self._session() as session:
            rows = session.execute(
                select(ProviderConnectionActionRecord, ProviderConnectionRecord)
                .join(
                    ProviderConnectionRecord,
                    ProviderConnectionRecord.id == ProviderConnectionActionRecord.connection_id,
                )
                .where(ProviderConnectionActionRecord.status.in_(ACTIVE_STATUSES))
            ).all()
            return tuple(self._action_domain(action, connection) for action, connection in rows)

    @staticmethod
    def _action_domain(
        row: ProviderConnectionActionRecord,
        connection: ProviderConnectionRecord,
    ) -> ProviderConnectionAction:
        return ProviderConnectionAction(
            public_id=row.public_id,
            organization_id=str(row.organization_id),
            connection_public_id=connection.public_id,
            accepted_connection_version=row.accepted_connection_version,
            version=row.version,
            action=row.action,  # type: ignore[arg-type]
            capability=row.capability,
            target=(
                _TARGET_ADAPTER.validate_python(row.target) if row.target is not None else None
            ),
            target_fingerprint=row.target_fingerprint,
            verification_kind=row.verification_kind,
            status=row.status,
            runtime_revision=row.runtime_revision,
            policy_revision=row.policy_revision,
            failure_code=row.failure_code,
            cancel_requested=row.cancel_requested,
            actor_user_id=str(row.actor_user_id),
            created_at=row.created_at,
            updated_at=row.updated_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
        )


# Compatibility aliases for the old physical table name. New code must import
# ProviderConnectionRecord and SqlAlchemyProviderConnectionStore directly.
ModelProvider = ProviderConnectionRecord
