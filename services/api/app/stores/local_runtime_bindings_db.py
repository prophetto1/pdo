"""PostgreSQL authority for PDO local-runtime enrollment and delivery cursors."""

from __future__ import annotations

import hmac
import secrets
import uuid
from datetime import datetime
from typing import Callable

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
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
from google.protobuf.timestamp_pb2 import Timestamp

from app.database import create_database_engine, normalize_database_url
from app.local_runtime_bindings import (
    AuthenticatedBinding,
    BindingAuthenticationError,
    BindingNotFoundError,
    BindingView,
    ClientFrameAcceptance,
    EnrollmentDeniedError,
    EnrollmentGrant,
    OutOfOrderClientFrameError,
    RevokedBindingError,
    ScopeMismatchError,
    ServerCursorError,
    ServerOutboxFrame,
)
from app.stores.base import Base
from app.stores.identity_db import Organization, Project
from pdo.local_runtime.v1 import common_pb2, control_pb2


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _enrollment_public_id() -> str:
    return f"lre_{secrets.token_hex(16)}"


def _binding_public_id() -> str:
    return f"lrb_{secrets.token_hex(16)}"


class LocalRuntimeEnrollment(Base):
    __tablename__ = "local_runtime_enrollments"
    __table_args__ = (
        CheckConstraint(
            "public_id LIKE 'lre\\_%' ESCAPE '\\'",
            name="ck_local_runtime_enrollments_public_id",
        ),
        CheckConstraint(
            "secret_hash ~ '^[0-9a-f]{64}$'",
            name="ck_local_runtime_enrollments_secret_hash",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_local_runtime_enrollments_expiry",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_local_runtime_enrollments_project_scope",
            ondelete="CASCADE",
        ),
        UniqueConstraint("public_id", name="uq_local_runtime_enrollments_public_id"),
        UniqueConstraint("secret_hash", name="uq_local_runtime_enrollments_secret_hash"),
        Index("ix_local_runtime_enrollments_expiry_consumed", "expires_at", "consumed_at"),
        Index(
            "ix_local_runtime_enrollments_scope_created",
            "organization_id",
            "project_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    secret_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    def __repr__(self) -> str:
        return f"LocalRuntimeEnrollment(public_id={self.public_id!r}, secret_hash=<redacted>)"


class LocalRuntimeBinding(Base):
    __tablename__ = "local_runtime_bindings"
    __table_args__ = (
        CheckConstraint(
            "public_id LIKE 'lrb\\_%' ESCAPE '\\'",
            name="ck_local_runtime_bindings_public_id",
        ),
        CheckConstraint(
            "credential_hash ~ '^[0-9a-f]{64}$'",
            name="ck_local_runtime_bindings_credential_hash",
        ),
        CheckConstraint("runtime_platform = 'windows'", name="ck_local_runtime_bindings_platform"),
        CheckConstraint("protocol_version = 1", name="ck_local_runtime_bindings_protocol_version"),
        CheckConstraint("status IN ('active', 'revoked')", name="ck_local_runtime_bindings_status"),
        CheckConstraint(
            "last_accepted_client_sequence >= 0 AND next_server_sequence > 0 "
            "AND last_acknowledged_server_sequence >= 0 "
            "AND last_acknowledged_server_sequence < next_server_sequence",
            name="ck_local_runtime_bindings_sequences",
        ),
        CheckConstraint(
            "(status = 'active' AND revoked_at IS NULL AND revoked_by_user_id IS NULL "
            "AND revocation_reason IS NULL) OR "
            "(status = 'revoked' AND revoked_at IS NOT NULL "
            "AND revoked_by_user_id IS NOT NULL AND revocation_reason IS NOT NULL)",
            name="ck_local_runtime_bindings_revocation",
        ),
        CheckConstraint(
            "jsonb_typeof(capabilities) = 'array' AND jsonb_array_length(capabilities) > 0",
            name="ck_local_runtime_bindings_capabilities",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_local_runtime_bindings_project_scope",
            ondelete="CASCADE",
        ),
        UniqueConstraint("public_id", name="uq_local_runtime_bindings_public_id"),
        UniqueConstraint("credential_hash", name="uq_local_runtime_bindings_credential_hash"),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "installation_id",
            name="uq_local_runtime_bindings_scope_installation",
        ),
        Index(
            "ix_local_runtime_bindings_scope_status",
            "organization_id",
            "project_id",
            "status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    installation_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    machine_label: Mapped[str] = mapped_column(String(160), nullable=False)
    runtime_platform: Mapped[str] = mapped_column(String(32), nullable=False)
    runtime_version: Mapped[str] = mapped_column(String(64), nullable=False)
    protocol_version: Mapped[int] = mapped_column(Integer(), nullable=False)
    credential_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    capabilities: Mapped[list[str]] = mapped_column(JSONB(), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    last_accepted_client_sequence: Mapped[int] = mapped_column(
        BigInteger(), nullable=False, default=0
    )
    last_accepted_client_message_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True
    )
    next_server_sequence: Mapped[int] = mapped_column(BigInteger(), nullable=False, default=1)
    last_acknowledged_server_sequence: Mapped[int] = mapped_column(
        BigInteger(), nullable=False, default=0
    )
    last_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_disconnected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    revocation_reason: Mapped[str | None] = mapped_column(String(400), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    def __repr__(self) -> str:
        return f"LocalRuntimeBinding(public_id={self.public_id!r}, credential_hash=<redacted>)"


class LocalRuntimeClientReceipt(Base):
    __tablename__ = "local_runtime_client_receipts"
    __table_args__ = (
        CheckConstraint(
            "sequence > 0",
            name="ck_local_runtime_client_receipts_sequence",
        ),
        UniqueConstraint(
            "binding_id",
            "message_id",
            name="uq_local_runtime_client_receipts_binding_message",
        ),
        UniqueConstraint(
            "binding_id",
            "sequence",
            name="uq_local_runtime_client_receipts_binding_sequence",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    binding_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("local_runtime_bindings.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[str] = mapped_column(String(36), nullable=False)
    sequence: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LocalRuntimeServerFrame(Base):
    __tablename__ = "local_runtime_server_frames"
    __table_args__ = (
        CheckConstraint("sequence > 0", name="ck_local_runtime_server_frames_sequence"),
        CheckConstraint(
            "frame_kind IN ('diagnostic_request', 'revoke_notice')",
            name="ck_local_runtime_server_frames_kind",
        ),
        CheckConstraint(
            "octet_length(serialized_frame) BETWEEN 1 AND 1048576",
            name="ck_local_runtime_server_frames_size",
        ),
        UniqueConstraint(
            "binding_id",
            "message_id",
            name="uq_local_runtime_server_frames_binding_message",
        ),
        UniqueConstraint(
            "binding_id",
            "sequence",
            name="uq_local_runtime_server_frames_binding_sequence",
        ),
        Index(
            "ix_local_runtime_server_frames_unacknowledged",
            "binding_id",
            "sequence",
            postgresql_where=text("acknowledged_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    binding_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("local_runtime_bindings.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[str] = mapped_column(String(36), nullable=False)
    sequence: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    frame_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    serialized_frame: Mapped[bytes] = mapped_column(LargeBinary(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SqlAlchemyLocalRuntimeBindingStore:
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

    @staticmethod
    def _view(session: Session, row: LocalRuntimeBinding) -> BindingView:
        organization_public_id = session.scalar(
            select(Organization.public_id).where(Organization.id == row.organization_id)
        )
        project_public_id = session.scalar(
            select(Project.project_public_id).where(
                Project.organization_id == row.organization_id,
                Project.id == row.project_id,
            )
        )
        if organization_public_id is None or project_public_id is None:
            raise BindingNotFoundError("binding scope is unavailable")
        return BindingView(
            binding_public_id=row.public_id,
            organization_id=str(row.organization_id),
            project_id=str(row.project_id),
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            created_by_user_id=str(row.created_by_user_id),
            installation_id=str(row.installation_id),
            machine_label=row.machine_label,
            runtime_platform=row.runtime_platform,
            runtime_version=row.runtime_version,
            protocol_version=row.protocol_version,
            capabilities=tuple(sorted(row.capabilities)),
            status=row.status,
            last_accepted_client_sequence=row.last_accepted_client_sequence,
            next_server_sequence=row.next_server_sequence,
            last_acknowledged_server_sequence=row.last_acknowledged_server_sequence,
            last_connected_at=row.last_connected_at,
            last_seen_at=row.last_seen_at,
            last_disconnected_at=row.last_disconnected_at,
            revoked_at=row.revoked_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _authenticated(session: Session, row: LocalRuntimeBinding) -> AuthenticatedBinding:
        view = SqlAlchemyLocalRuntimeBindingStore._view(session, row)
        return AuthenticatedBinding(
            binding_public_id=view.binding_public_id,
            organization_id=view.organization_id,
            project_id=view.project_id,
            organization_public_id=view.organization_public_id,
            project_public_id=view.project_public_id,
            created_by_user_id=view.created_by_user_id,
            installation_id=view.installation_id,
            machine_label=view.machine_label,
            runtime_platform=view.runtime_platform,
            runtime_version=view.runtime_version,
            protocol_version=view.protocol_version,
            capabilities=view.capabilities,
            last_accepted_client_sequence=view.last_accepted_client_sequence,
            last_acknowledged_server_sequence=view.last_acknowledged_server_sequence,
            next_server_sequence=view.next_server_sequence,
        )

    def create_enrollment(
        self,
        *,
        organization_id: str,
        project_id: str,
        actor_user_id: str,
        secret_hash: str,
        raw_secret: str,
        now: datetime,
        expires_at: datetime,
    ) -> EnrollmentGrant:
        row = LocalRuntimeEnrollment(
            public_id=_enrollment_public_id(),
            organization_id=_uuid(organization_id),
            project_id=_uuid(project_id),
            created_by_user_id=_uuid(actor_user_id),
            secret_hash=secret_hash,
            expires_at=expires_at,
            created_at=now,
            updated_at=now,
        )
        with self._sessions() as session:
            session.add(row)
            session.commit()
        return EnrollmentGrant(
            enrollment_public_id=row.public_id,
            enrollment_secret=raw_secret,
            expires_at=row.expires_at,
        )

    def redeem_enrollment(
        self,
        *,
        enrollment_secret_hash: str,
        binding_credential_hash: str,
        installation_id: str,
        machine_label: str,
        runtime_platform: str,
        runtime_version: str,
        protocol_version: int,
        capabilities: tuple[str, ...],
        now: datetime,
    ) -> BindingView:
        with self._sessions() as session:
            try:
                with session.begin():
                    enrollment = session.scalar(
                        select(LocalRuntimeEnrollment)
                        .where(LocalRuntimeEnrollment.secret_hash == enrollment_secret_hash)
                        .with_for_update()
                    )
                    if (
                        enrollment is None
                        or enrollment.consumed_at is not None
                        or enrollment.expires_at <= now
                        or not hmac.compare_digest(enrollment.secret_hash, enrollment_secret_hash)
                    ):
                        raise EnrollmentDeniedError("enrollment cannot be redeemed")
                    binding = LocalRuntimeBinding(
                        public_id=_binding_public_id(),
                        organization_id=enrollment.organization_id,
                        project_id=enrollment.project_id,
                        created_by_user_id=enrollment.created_by_user_id,
                        installation_id=_uuid(installation_id),
                        machine_label=machine_label,
                        runtime_platform=runtime_platform,
                        runtime_version=runtime_version,
                        protocol_version=protocol_version,
                        credential_hash=binding_credential_hash,
                        capabilities=list(capabilities),
                        status="active",
                        last_accepted_client_sequence=0,
                        next_server_sequence=1,
                        last_acknowledged_server_sequence=0,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(binding)
                    enrollment.consumed_at = now
                    enrollment.updated_at = now
                    session.flush()
                    view = self._view(session, binding)
                return view
            except EnrollmentDeniedError:
                raise
            except IntegrityError as error:
                session.rollback()
                raise EnrollmentDeniedError("enrollment cannot be redeemed") from error

    def authenticate_binding(self, *, credential_hash: str) -> AuthenticatedBinding:
        with self._sessions() as session:
            row = session.scalar(
                select(LocalRuntimeBinding).where(
                    LocalRuntimeBinding.credential_hash == credential_hash
                )
            )
            if row is None or not hmac.compare_digest(row.credential_hash, credential_hash):
                raise BindingAuthenticationError("binding authentication failed")
            if row.status == "revoked":
                raise RevokedBindingError("binding authentication failed")
            return self._authenticated(session, row)

    def list_bindings(self, *, organization_id: str, project_id: str) -> tuple[BindingView, ...]:
        with self._sessions() as session:
            rows = session.scalars(
                select(LocalRuntimeBinding)
                .where(
                    LocalRuntimeBinding.organization_id == _uuid(organization_id),
                    LocalRuntimeBinding.project_id == _uuid(project_id),
                )
                .order_by(LocalRuntimeBinding.created_at.asc())
            ).all()
            return tuple(self._view(session, row) for row in rows)

    def get_binding(
        self,
        *,
        organization_id: str,
        project_id: str,
        binding_public_id: str,
    ) -> BindingView | None:
        with self._sessions() as session:
            row = session.scalar(
                select(LocalRuntimeBinding).where(
                    LocalRuntimeBinding.organization_id == _uuid(organization_id),
                    LocalRuntimeBinding.project_id == _uuid(project_id),
                    LocalRuntimeBinding.public_id == binding_public_id,
                )
            )
            return None if row is None else self._view(session, row)

    def revoke_binding(
        self,
        *,
        organization_id: str,
        project_id: str,
        binding_public_id: str,
        actor_user_id: str,
        reason: str,
        now: datetime,
    ) -> BindingView:
        with self._sessions() as session, session.begin():
            row = session.scalar(
                select(LocalRuntimeBinding)
                .where(
                    LocalRuntimeBinding.organization_id == _uuid(organization_id),
                    LocalRuntimeBinding.project_id == _uuid(project_id),
                    LocalRuntimeBinding.public_id == binding_public_id,
                )
                .with_for_update()
            )
            if row is None:
                raise BindingNotFoundError("binding is unavailable")
            if row.status == "active":
                message_id = str(uuid.uuid4())
                sequence = row.next_server_sequence
                timestamp = Timestamp()
                timestamp.FromDatetime(now)
                frame = control_pb2.ServerFrame(
                    metadata=common_pb2.FrameMetadata(
                        binding_id=row.public_id,
                        message_id=message_id,
                        sequence=sequence,
                        sent_at=timestamp,
                    ),
                    revoke_notice=control_pb2.RevokeNotice(
                        safe_reason="binding revoked",
                        revoked_at=timestamp,
                    ),
                )
                session.add(
                    LocalRuntimeServerFrame(
                        binding_id=row.id,
                        message_id=message_id,
                        sequence=sequence,
                        frame_kind="revoke_notice",
                        serialized_frame=frame.SerializeToString(),
                        created_at=now,
                    )
                )
                row.next_server_sequence = sequence + 1
                row.status = "revoked"
                row.revoked_at = now
                row.revoked_by_user_id = _uuid(actor_user_id)
                row.revocation_reason = reason
                row.updated_at = now
                session.execute(
                    text("SELECT pg_notify('pdo_local_runtime_revoked', :binding_public_id)"),
                    {"binding_public_id": row.public_id},
                )
            session.flush()
            return self._view(session, row)

    def accept_client_frame(
        self,
        *,
        binding_public_id: str,
        organization_id: str,
        project_id: str,
        message_id: str,
        sequence: int,
        acknowledged_server_message_id: str | None,
        acknowledged_server_sequence: int | None,
        apply_effect: Callable[[Session], None] | None,
        now: datetime,
    ) -> ClientFrameAcceptance:
        with self._sessions() as session, session.begin():
            row = session.scalar(
                select(LocalRuntimeBinding)
                .where(LocalRuntimeBinding.public_id == binding_public_id)
                .with_for_update()
            )
            if row is None:
                raise ScopeMismatchError("binding scope does not match")
            if row.organization_id != _uuid(organization_id) or row.project_id != _uuid(project_id):
                raise ScopeMismatchError("binding scope does not match")
            if row.status == "revoked":
                raise RevokedBindingError("binding is revoked")
            receipt = session.scalar(
                select(LocalRuntimeClientReceipt).where(
                    LocalRuntimeClientReceipt.binding_id == row.id,
                    (
                        (LocalRuntimeClientReceipt.sequence == sequence)
                        | (LocalRuntimeClientReceipt.message_id == message_id)
                    ),
                )
            )
            if receipt is not None:
                if receipt.sequence != sequence or receipt.message_id != message_id:
                    raise OutOfOrderClientFrameError("client frame identity changed")
                return ClientFrameAcceptance(
                    accepted_sequence=row.last_accepted_client_sequence,
                    applied=False,
                )
            if sequence <= row.last_accepted_client_sequence:
                raise OutOfOrderClientFrameError("client frame identity is not retained")
            if sequence != row.last_accepted_client_sequence + 1:
                raise OutOfOrderClientFrameError("client sequence is not contiguous")
            if acknowledged_server_sequence is not None:
                if acknowledged_server_message_id is None:
                    raise ServerCursorError("server acknowledgement identity is incomplete")
                self._acknowledge_server_frame(
                    session,
                    row,
                    acknowledged_sequence=acknowledged_server_sequence,
                    acknowledged_message_id=acknowledged_server_message_id,
                    now=now,
                )
            if apply_effect is not None:
                apply_effect(session)
            session.add(
                LocalRuntimeClientReceipt(
                    binding_id=row.id,
                    message_id=message_id,
                    sequence=sequence,
                    received_at=now,
                )
            )
            row.last_accepted_client_sequence = sequence
            row.last_accepted_client_message_id = message_id
            row.last_seen_at = now
            row.updated_at = now
            session.flush()
            return ClientFrameAcceptance(accepted_sequence=sequence, applied=True)

    def enqueue_server_frame(
        self,
        *,
        binding_public_id: str,
        message_id: str,
        frame_kind: str,
        serialized_frame: bytes,
        now: datetime,
    ) -> ServerOutboxFrame:
        with self._sessions() as session, session.begin():
            binding = session.scalar(
                select(LocalRuntimeBinding)
                .where(LocalRuntimeBinding.public_id == binding_public_id)
                .with_for_update()
            )
            if binding is None:
                raise BindingNotFoundError("binding is unavailable")
            if binding.status == "revoked":
                raise RevokedBindingError("binding is revoked")
            sequence = binding.next_server_sequence
            row = LocalRuntimeServerFrame(
                binding_id=binding.id,
                message_id=message_id,
                sequence=sequence,
                frame_kind=frame_kind,
                serialized_frame=serialized_frame,
                created_at=now,
            )
            session.add(row)
            binding.next_server_sequence = sequence + 1
            binding.updated_at = now
            session.flush()
            session.execute(
                text("SELECT pg_notify('pdo_local_runtime_frame_ready', :binding_public_id)"),
                {"binding_public_id": binding.public_id},
            )
            return ServerOutboxFrame(
                binding_public_id=binding.public_id,
                message_id=row.message_id,
                sequence=row.sequence,
                frame_kind=row.frame_kind,
                serialized_frame=bytes(row.serialized_frame),
                created_at=row.created_at,
            )

    def acknowledge_server_sequence(
        self,
        *,
        binding_public_id: str,
        acknowledged_sequence: int,
        acknowledged_message_id: str,
        now: datetime,
    ) -> int:
        with self._sessions() as session, session.begin():
            binding = session.scalar(
                select(LocalRuntimeBinding)
                .where(LocalRuntimeBinding.public_id == binding_public_id)
                .with_for_update()
            )
            if binding is None:
                raise BindingNotFoundError("binding is unavailable")
            return self._acknowledge_server_frame(
                session,
                binding,
                acknowledged_sequence=acknowledged_sequence,
                acknowledged_message_id=acknowledged_message_id,
                now=now,
            )

    @staticmethod
    def _acknowledge_server_frame(
        session: Session,
        binding: LocalRuntimeBinding,
        *,
        acknowledged_sequence: int,
        acknowledged_message_id: str,
        now: datetime,
    ) -> int:
        current = binding.last_acknowledged_server_sequence
        highest_allocated = binding.next_server_sequence - 1
        if acknowledged_sequence > highest_allocated:
            raise ServerCursorError("server acknowledgement is ahead of allocation")
        if acknowledged_sequence <= current:
            raise ServerCursorError("server acknowledgement is not ahead of the durable cursor")
        acknowledged_frame = session.scalar(
            select(LocalRuntimeServerFrame)
            .where(
                LocalRuntimeServerFrame.binding_id == binding.id,
                LocalRuntimeServerFrame.sequence == acknowledged_sequence,
            )
            .with_for_update()
        )
        if (
            acknowledged_frame is None
            or acknowledged_frame.message_id != acknowledged_message_id
        ):
            raise ServerCursorError("server acknowledgement identity does not match")
        count = session.scalar(
            select(func.count(LocalRuntimeServerFrame.id)).where(
                LocalRuntimeServerFrame.binding_id == binding.id,
                LocalRuntimeServerFrame.sequence > current,
                LocalRuntimeServerFrame.sequence <= acknowledged_sequence,
            )
        )
        if count != acknowledged_sequence - current:
            raise ServerCursorError("server acknowledgement is not contiguous")
        session.execute(
            delete(LocalRuntimeServerFrame).where(
                LocalRuntimeServerFrame.binding_id == binding.id,
                LocalRuntimeServerFrame.sequence <= acknowledged_sequence,
            )
        )
        binding.last_acknowledged_server_sequence = acknowledged_sequence
        binding.updated_at = now
        return acknowledged_sequence

    def list_unacknowledged_server_frames(
        self, *, binding_public_id: str, after_sequence: int
    ) -> tuple[ServerOutboxFrame, ...]:
        with self._sessions() as session:
            binding = session.scalar(
                select(LocalRuntimeBinding).where(
                    LocalRuntimeBinding.public_id == binding_public_id
                )
            )
            if binding is None:
                raise BindingNotFoundError("binding is unavailable")
            rows = session.scalars(
                select(LocalRuntimeServerFrame)
                .where(
                    LocalRuntimeServerFrame.binding_id == binding.id,
                    LocalRuntimeServerFrame.acknowledged_at.is_(None),
                    LocalRuntimeServerFrame.sequence > after_sequence,
                )
                .order_by(LocalRuntimeServerFrame.sequence.asc())
            ).all()
            return tuple(
                ServerOutboxFrame(
                    binding_public_id=binding.public_id,
                    message_id=row.message_id,
                    sequence=row.sequence,
                    frame_kind=row.frame_kind,
                    serialized_frame=bytes(row.serialized_frame),
                    created_at=row.created_at,
                )
                for row in rows
            )

    def _timestamp(self, binding_public_id: str, field: str, now: datetime) -> None:
        with self._sessions() as session, session.begin():
            row = session.scalar(
                select(LocalRuntimeBinding)
                .where(LocalRuntimeBinding.public_id == binding_public_id)
                .with_for_update()
            )
            if row is None or row.status != "active":
                raise BindingNotFoundError("binding is unavailable")
            setattr(row, field, now)
            row.updated_at = now

    def mark_connected(self, *, binding_public_id: str, now: datetime) -> None:
        self._timestamp(binding_public_id, "last_connected_at", now)

    def mark_seen(self, *, binding_public_id: str, now: datetime) -> None:
        self._timestamp(binding_public_id, "last_seen_at", now)

    def mark_disconnected(self, *, binding_public_id: str, now: datetime) -> None:
        self._timestamp(binding_public_id, "last_disconnected_at", now)
