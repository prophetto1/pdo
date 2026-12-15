"""Postgres-owned lifecycle for repository actor runtime sessions."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.agent_harnesses import (
    SERVER_OWNED_AGENT_HARNESS_IDS,
    agent_harness_runtime,
)
from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base
from app.stores.identity_db import Organization, Project
from app.stores.repository_catalog_db import PlatformRepository, RepositoryAttachment


ACTIVE_STATUSES = frozenset(
    {"resolving", "launching", "online", "reconnecting", "stopping", "stop_failed"}
)


def _process_exit_transition(
    status: str,
) -> tuple[str, str | None, str | None] | None:
    if status == "launching":
        return (
            "failed",
            "runtime_exited_before_registration",
            "The runtime process exited before registration completed.",
        )
    if status in {"online", "reconnecting"}:
        return (
            "failed",
            "runtime_exited",
            "The runtime process exited unexpectedly.",
        )
    if status in {"stopping", "stop_failed"}:
        return ("stopped", None, None)
    return None


def _process_unowned_transition(
    status: str,
) -> tuple[str, str, str] | None:
    if status in {"launching", "online", "reconnecting", "stopping", "stop_failed"}:
        return (
            "stop_failed",
            "runtime_process_unowned",
            "This API process no longer owns the runtime process handle; "
            "the actor lease is retained until process exit is confirmed.",
        )
    return None


def _now() -> datetime:
    return datetime.now(UTC)


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _new_public_id() -> str:
    return f"rt_{secrets.token_hex(16)}"


class ActorRuntimeActiveError(RuntimeError):
    """One organization-scoped individual already owns an active runtime lease."""


class RuntimeRegistrationMismatchError(RuntimeError):
    """Wrapper metadata does not match the persisted launching session."""


class AgentRuntimeSession(Base):
    __tablename__ = "agent_runtime_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('resolving', 'launching', 'online', 'reconnecting', 'stopping', 'stopped', 'failed', 'stop_failed')",
            name="ck_agent_runtime_sessions_status",
        ),
        UniqueConstraint("public_id", name="uq_agent_runtime_sessions_public_id"),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_agent_runtime_sessions_organization_project",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            [
                "repository_attachment_id",
                "organization_id",
                "project_id",
                "repository_id",
                "chat_session_id",
            ],
            [
                "repository_attachments.id",
                "repository_attachments.organization_id",
                "repository_attachments.project_id",
                "repository_attachments.repository_id",
                "repository_attachments.chat_session_id",
            ],
            name="fk_agent_runtime_sessions_attachment_scope",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "(project_session_id IS NULL) = (selected_chat_session_id IS NULL)",
            name="ck_runtime_selected_chat_pair",
        ),
        ForeignKeyConstraint(
            ["project_session_id", "organization_id", "project_id"],
            ["project_sessions.id", "project_sessions.organization_id", "project_sessions.project_id"],
            name="fk_runtime_scope_catalog", ondelete="RESTRICT", deferrable=True, initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["project_session_id", "chat_session_id"],
            ["project_session_chats.project_session_id", "project_session_chats.chat_session_id"],
            name="fk_runtime_parent_membership", ondelete="RESTRICT", deferrable=True, initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["project_session_id", "selected_chat_session_id"],
            ["project_session_chats.project_session_id", "project_session_chats.chat_session_id"],
            name="fk_runtime_selected_membership", ondelete="RESTRICT", deferrable=True, initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["selected_chat_session_id", "organization_id", "project_id"],
            ["chat_sessions.id", "chat_sessions.organization_id", "chat_sessions.project_id"],
            name="fk_runtime_selected_project", ondelete="RESTRICT", deferrable=True, initially="DEFERRED",
        ),
        Index(
            "ix_agent_runtime_sessions_room_created",
            "organization_id",
            "project_id",
            "chat_session_id",
            "created_at",
        ),
        Index(
            "uq_agent_runtime_sessions_active_org_actor",
            "organization_id",
            "actor_id",
            unique=True,
            postgresql_where=(
                text(
                    "status IN ('resolving', 'launching', 'online', 'reconnecting', 'stopping', 'stop_failed')"
                )
            ),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(64), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    repository_attachment_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    chat_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    selected_chat_session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    actor_id: Mapped[str] = mapped_column(String(160), nullable=False)
    actor_slot: Mapped[str | None] = mapped_column(String(160), nullable=True)
    actor_role: Mapped[str | None] = mapped_column(String(80), nullable=True)
    harness_profile_id: Mapped[str] = mapped_column(String(160), nullable=False)
    model_profile_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    provider_base: Mapped[str] = mapped_column(String(80), nullable=False)
    provider_connection_id: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    provider_connection_version: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    catalog_composition_revision: Mapped[str | None] = mapped_column(
        String(256), nullable=True
    )
    target_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provider_model_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    provider_variant_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_adapter_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_adapter_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    readiness_verification_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), nullable=True
    )
    provider_runtime_profile_id: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    provider_runtime_revision: Mapped[str | None] = mapped_column(
        String(256), nullable=True
    )
    provider_auth_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    wrapper_pid: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    runtime_instance_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="resolving")
    failure_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    failure_detail: Mapped[str | None] = mapped_column(Text(), nullable=True)
    connection_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    socket_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    socket_last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    socket_disconnected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SqlAlchemyRuntimeInvocationStore:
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

    def create_resolving(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        repository_id: str | uuid.UUID,
        repository_attachment_id: str | uuid.UUID,
        chat_session_id: str | uuid.UUID,
        actor_id: str,
        harness_profile_id: str,
        model_profile_id: str | None,
        provider_base: str,
        created_by_user_id: str | uuid.UUID,
        project_session_id: str | uuid.UUID | None = None,
        selected_chat_session_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any]:
        from app.runtime.chat_scope import RuntimeChatScopeError
        from app.stores.session_chats_db import lock_runtime_chat_scope, runtime_scope_from_locked

        if (project_session_id is None) != (selected_chat_session_id is None):
            raise RuntimeChatScopeError()
        now = _now()
        connection_token = secrets.token_urlsafe(48)
        row = AgentRuntimeSession(
            id=uuid.uuid4(),
            public_id=_new_public_id(),
            organization_id=_uuid(organization_id),
            project_id=_uuid(project_id),
            repository_id=_uuid(repository_id),
            repository_attachment_id=_uuid(repository_attachment_id),
            chat_session_id=_uuid(chat_session_id),
            actor_id=str(actor_id),
            harness_profile_id=str(harness_profile_id),
            model_profile_id=model_profile_id,
            provider_base=str(provider_base),
            status="resolving",
            connection_token_hash=hashlib.sha256(
                connection_token.encode("utf-8")
            ).hexdigest(),
            created_by_user_id=_uuid(created_by_user_id),
            created_at=now,
            updated_at=now,
        )
        with self._sessions() as session:
            locked = lock_runtime_chat_scope(
                session, organization_id=organization_id, project_id=project_id,
                parent_chat_session_id=chat_session_id,
                selected_chat_session_id=selected_chat_session_id or chat_session_id,
            )
            resolved = runtime_scope_from_locked(locked, require_open=True)
            if resolved is None:
                raise LookupError("runtime room project scope is unavailable")
            if project_session_id is not None and str(project_session_id) != resolved.project_session_id:
                raise RuntimeChatScopeError()
            attachment = session.scalar(select(RepositoryAttachment.id).join(
                Project, Project.id == RepositoryAttachment.project_id,
            ).join(Organization, Organization.id == Project.organization_id).where(
                RepositoryAttachment.id == _uuid(repository_attachment_id),
                RepositoryAttachment.organization_id == _uuid(organization_id),
                RepositoryAttachment.project_id == _uuid(project_id),
                RepositoryAttachment.repository_id == _uuid(repository_id),
                RepositoryAttachment.chat_session_id == _uuid(chat_session_id),
                RepositoryAttachment.state == "active",
                Project.status == "active", Organization.status == "active",
            ))
            if attachment is None:
                raise LookupError("runtime room attachment scope is unavailable")
            row.project_session_id = _uuid(resolved.project_session_id) if resolved.project_session_id else None
            row.selected_chat_session_id = _uuid(resolved.delivery_chat_session_id) if resolved.project_session_id else None
            session.add(row)
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                active = session.scalar(
                    select(AgentRuntimeSession.id).where(
                        AgentRuntimeSession.organization_id == _uuid(organization_id),
                        AgentRuntimeSession.actor_id == str(actor_id),
                        AgentRuntimeSession.status.in_(ACTIVE_STATUSES),
                    )
                )
                if active is not None:
                    raise ActorRuntimeActiveError(
                        "actor already has an active runtime in this organization"
                    ) from exc
                raise
        result = _row_dict(row)
        result["_connection_token"] = connection_token
        return result

    def get_by_public_id(self, public_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession).where(
                    AgentRuntimeSession.public_id == str(public_id)
                )
            )
            return _row_dict(row) if row is not None else None

    def list_for_room(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        chat_session_id: str | uuid.UUID,
        repository_attachment_id: str | uuid.UUID,
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.scalars(
                select(AgentRuntimeSession)
                .where(
                    AgentRuntimeSession.organization_id == _uuid(organization_id),
                    AgentRuntimeSession.project_id == _uuid(project_id),
                    AgentRuntimeSession.chat_session_id == _uuid(chat_session_id),
                    AgentRuntimeSession.repository_attachment_id
                    == _uuid(repository_attachment_id),
                )
                .order_by(AgentRuntimeSession.created_at.desc())
            ).all()
            return [_row_dict(row) for row in rows]

    def get_owned(
        self,
        public_id: str,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        repository_id: str | uuid.UUID,
        repository_attachment_id: str | uuid.UUID,
        chat_session_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession).where(
                    AgentRuntimeSession.public_id == str(public_id),
                    AgentRuntimeSession.organization_id == _uuid(organization_id),
                    AgentRuntimeSession.project_id == _uuid(project_id),
                    AgentRuntimeSession.repository_id == _uuid(repository_id),
                    AgentRuntimeSession.repository_attachment_id
                    == _uuid(repository_attachment_id),
                    AgentRuntimeSession.chat_session_id == _uuid(chat_session_id),
                )
            )
            return _row_dict(row) if row is not None else None

    def mark_launching(
        self,
        public_id: str,
        *,
        actor_slot: str | None,
        actor_role: str | None,
        provider_base: str,
        wrapper_pid: int | None,
    ) -> dict[str, Any]:
        return self._transition(
            public_id,
            allowed={"resolving"},
            status="launching",
            actor_slot=actor_slot,
            actor_role=actor_role,
            provider_base=provider_base,
            wrapper_pid=int(wrapper_pid) if wrapper_pid is not None else None,
            failure_code=None,
            failure_detail=None,
        )

    def mark_provider_launching(
        self,
        public_id: str,
        *,
        actor_slot: str | None,
        actor_role: str | None,
        connection_public_id: str,
        connection_version: int,
        catalog_composition_revision: str,
        target_fingerprint: str,
        provider_id: str,
        provider_model_id: str,
        provider_variant_id: str | None,
        provider_adapter_id: str,
        provider_adapter_hash: str,
        readiness_verification_public_id: str,
        provider_runtime_profile_id: str | None,
        provider_runtime_revision: str,
        provider_auth_kind: str,
    ) -> dict[str, Any]:
        """Bind the exact safe provider plan before a server-owned launch."""

        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession)
                .where(AgentRuntimeSession.public_id == str(public_id))
                .with_for_update()
            )
            if row is None or row.status != "resolving":
                raise ValueError("runtime session cannot bind a provider plan")
            connection = session.execute(
                text(
                    "SELECT id, version FROM model_providers "
                    "WHERE organization_id = :organization_id AND public_id = :public_id"
                ),
                {
                    "organization_id": row.organization_id,
                    "public_id": str(connection_public_id),
                },
            ).first()
            verification = session.execute(
                text(
                    "SELECT v.id FROM provider_connection_verifications v "
                    "JOIN model_providers c ON c.id = v.connection_id "
                    "WHERE c.organization_id = :organization_id "
                    "AND c.public_id = :connection_public_id "
                    "AND v.public_id = :verification_public_id "
                    "AND v.connection_version = :connection_version "
                    "AND v.target_fingerprint = :target_fingerprint "
                    "AND v.passed = true"
                ),
                {
                    "organization_id": row.organization_id,
                    "connection_public_id": str(connection_public_id),
                    "verification_public_id": str(readiness_verification_public_id),
                    "connection_version": int(connection_version),
                    "target_fingerprint": str(target_fingerprint),
                },
            ).first()
            if (
                connection is None
                or int(connection.version) != int(connection_version)
                or verification is None
            ):
                raise ValueError("provider launch binding is no longer current")
            row.status = "launching"
            row.actor_slot = actor_slot
            row.actor_role = actor_role
            row.provider_base = agent_harness_runtime(row.harness_profile_id)[0]
            row.wrapper_pid = None
            row.provider_connection_id = int(connection.id)
            row.provider_connection_version = int(connection_version)
            row.catalog_composition_revision = str(catalog_composition_revision)
            row.target_fingerprint = str(target_fingerprint)
            row.provider_id = str(provider_id)
            row.provider_model_id = str(provider_model_id)
            row.provider_variant_id = provider_variant_id
            row.provider_adapter_id = str(provider_adapter_id)
            row.provider_adapter_hash = str(provider_adapter_hash)
            row.readiness_verification_id = _uuid(verification.id)
            row.provider_runtime_profile_id = provider_runtime_profile_id
            row.provider_runtime_revision = str(provider_runtime_revision)
            row.provider_auth_kind = str(provider_auth_kind)
            row.failure_code = None
            row.failure_detail = None
            row.updated_at = _now()
            session.commit()
            return _row_dict(row)

    def mark_server_owned_online(
        self,
        public_id: str,
        *,
        runtime_instance_name: str,
    ) -> dict[str, Any]:
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession)
                .where(AgentRuntimeSession.public_id == str(public_id))
                .with_for_update()
            )
            if (
                row is None
                or row.status != "launching"
                or row.harness_profile_id not in SERVER_OWNED_AGENT_HARNESS_IDS
                or row.provider_base
                != agent_harness_runtime(row.harness_profile_id)[0]
            ):
                raise ValueError("server-owned provider runtime is not launching")
            now = _now()
            row.status = "online"
            row.runtime_instance_name = str(runtime_instance_name)
            row.started_at = row.started_at or now
            row.updated_at = now
            session.commit()
            return _row_dict(row)

    def record_wrapper_pid(self, public_id: str, wrapper_pid: int) -> dict[str, Any]:
        """Record the owned process after launch without racing registration."""
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession)
                .where(AgentRuntimeSession.public_id == str(public_id))
                .with_for_update()
            )
            if row is None:
                raise LookupError("runtime session not found")
            if row.status not in {"launching", "online", "reconnecting"}:
                raise ValueError(
                    f"runtime session cannot record a process from {row.status}"
                )
            row.wrapper_pid = int(wrapper_pid)
            row.updated_at = _now()
            session.commit()
            return _row_dict(row)

    def mark_failed(self, public_id: str, *, code: str, detail: str) -> dict[str, Any]:
        return self._transition(
            public_id,
            allowed={"resolving", "launching", "reconnecting"},
            status="failed",
            failure_code=str(code)[:120],
            failure_detail=str(detail)[:2000],
            stopped_at=_now(),
        )

    def mark_stopping(self, public_id: str) -> dict[str, Any]:
        return self._transition(
            public_id,
            allowed={"launching", "online", "reconnecting", "stop_failed"},
            status="stopping",
        )

    def mark_registration_stopping(self, public_id: str) -> dict[str, Any]:
        """Claim an expired launch without releasing its process lease."""
        return self._transition(
            public_id,
            allowed={"launching"},
            status="stopping",
            failure_code="registration_timeout",
            failure_detail="The runtime did not register before its deadline.",
        )

    def restore_status(self, public_id: str, status: str) -> dict[str, Any]:
        if status not in {"launching", "online", "reconnecting", "stop_failed"}:
            raise ValueError("runtime status cannot be restored")
        return self._transition(public_id, allowed={"stopping"}, status=status)

    def mark_stopped(self, public_id: str) -> dict[str, Any]:
        return self._transition(
            public_id,
            allowed={"stopping", "launching", "online", "reconnecting", "stop_failed", "stopped"},
            status="stopped",
            stopped_at=_now(),
            failure_code=None,
            failure_detail=None,
        )

    def mark_stop_failed(self, public_id: str, *, detail: str) -> dict[str, Any]:
        return self._transition(
            public_id,
            allowed={"stopping"},
            status="stop_failed",
            failure_code="stop_failed",
            failure_detail=str(detail)[:2000],
        )

    def mark_process_unowned(self, public_id: str) -> dict[str, Any]:
        """Retain the lease when loss of a handle leaves process exit unproven."""
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession)
                .where(AgentRuntimeSession.public_id == str(public_id))
                .with_for_update()
            )
            if row is None:
                raise LookupError("runtime session not found")
            transition = _process_unowned_transition(row.status)
            if transition is None:
                return _row_dict(row)
            status, failure_code, failure_detail = transition
            now = _now()
            row.status = status
            row.failure_code = failure_code
            row.failure_detail = failure_detail
            row.stopped_at = None
            row.updated_at = now
            session.commit()
            return _row_dict(row)

    def reconcile_unowned_active(
        self,
        owned_runtime_ids: set[str],
    ) -> list[str]:
        """Quarantine unowned rows without releasing an unproven process lease.

        An API restart loses its local handles, not necessarily the processes.
        Another API process can also still own a live runtime. Neither absence
        proves exit, so the existing active stop_failed state reserves identity.
        """
        owned = {str(runtime_id) for runtime_id in owned_runtime_ids}
        with self._sessions() as session:
            rows = session.scalars(
                select(AgentRuntimeSession)
                .where(AgentRuntimeSession.status.in_(ACTIVE_STATUSES))
                .with_for_update()
            ).all()
            orphaned = [row for row in rows if row.public_id not in owned]
            if not orphaned:
                return []
            now = _now()
            for row in orphaned:
                row.status = "stop_failed"
                row.failure_code = "api_restarted"
                row.failure_detail = (
                    "The API restarted and no longer owns this runtime process; "
                    "the actor lease is retained until process exit is confirmed."
                )
                row.stopped_at = None
                row.updated_at = now
            session.commit()
            return sorted(row.public_id for row in orphaned)

    def mark_process_exited(
        self,
        public_id: str,
        returncode: int | None,
    ) -> dict[str, Any]:
        """Converge durable state when this API's exact wrapper handle exits."""
        del returncode
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession)
                .where(AgentRuntimeSession.public_id == str(public_id))
                .with_for_update()
            )
            if row is None:
                raise LookupError("runtime session not found")
            transition = _process_exit_transition(row.status)
            if transition is None:
                return _row_dict(row)
            status, failure_code, failure_detail = transition
            row.status = status
            row.failure_code = failure_code
            row.failure_detail = failure_detail
            row.stopped_at = _now()
            row.updated_at = row.stopped_at
            session.commit()
            return _row_dict(row)

    def mark_socket_connected(
        self,
        public_id: str,
        *,
        connection_token: str,
        runtime_instance_name: str,
    ) -> dict[str, Any]:
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession)
                .where(
                    AgentRuntimeSession.public_id == str(public_id),
                )
                .with_for_update()
            )
            if row is None or row.status not in {"launching", "online", "reconnecting"}:
                raise RuntimeRegistrationMismatchError(
                    "runtime socket does not match an active session"
                )
            if not _connection_token_matches(row, connection_token):
                raise RuntimeRegistrationMismatchError(
                    "runtime socket credential does not match the launch"
                )
            now = _now()
            row.status = "online"
            row.runtime_instance_name = str(runtime_instance_name)
            row.started_at = row.started_at or now
            row.socket_connected_at = now
            row.socket_last_seen_at = now
            row.socket_disconnected_at = None
            row.updated_at = now
            session.commit()
            return _row_dict(row)

    def validate_connection_token(
        self,
        public_id: str,
        connection_token: str,
    ) -> dict[str, Any]:
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession).where(
                    AgentRuntimeSession.public_id == str(public_id),
                    AgentRuntimeSession.status.in_({"launching", "online", "reconnecting"}),
                )
            )
            if row is None or not _connection_token_matches(row, connection_token):
                raise RuntimeRegistrationMismatchError(
                    "runtime connection credential does not match the launch"
                )
            return _row_dict(row)

    def touch_socket(self, public_id: str) -> dict[str, Any]:
        return self._transition(
            public_id,
            allowed={"online"},
            status="online",
            socket_last_seen_at=_now(),
        )

    def mark_socket_disconnected(self, public_id: str) -> dict[str, Any]:
        now = _now()
        return self._transition(
            public_id,
            allowed={"online", "reconnecting"},
            status="reconnecting",
            socket_disconnected_at=now,
            socket_last_seen_at=now,
        )

    def registration_candidate(self, public_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession).where(
                    AgentRuntimeSession.public_id == str(public_id),
                    AgentRuntimeSession.status == "launching",
                )
            )
            return _row_dict(row) if row is not None else None

    def validate_registration_exact(
        self,
        public_id: str,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        chat_session_id: str | uuid.UUID,
        repository_public_id: str,
        actor_id: str,
        harness_profile_id: str,
        model_profile_id: str | None,
        provider_base: str,
    ) -> dict[str, Any]:
        """Validate wrapper metadata before mutating the live registry."""
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession)
                .join(
                    PlatformRepository,
                    PlatformRepository.id == AgentRuntimeSession.repository_id,
                )
                .where(
                    AgentRuntimeSession.public_id == str(public_id),
                    AgentRuntimeSession.organization_id == _uuid(organization_id),
                    AgentRuntimeSession.project_id == _uuid(project_id),
                    AgentRuntimeSession.chat_session_id == _uuid(chat_session_id),
                    PlatformRepository.public_id == str(repository_public_id),
                )
            )
            if row is None or row.status not in {"launching", "online", "reconnecting"}:
                raise RuntimeRegistrationMismatchError(
                    "runtime registration does not match a launching session"
                )
            expected = (
                row.actor_id,
                row.harness_profile_id,
                row.model_profile_id,
                row.provider_base,
            )
            actual = (
                str(actor_id),
                str(harness_profile_id),
                model_profile_id,
                str(provider_base),
            )
            if expected != actual:
                raise RuntimeRegistrationMismatchError(
                    "runtime registration metadata does not match the launch"
                )
            return _row_dict(row)

    def find_active_runtime(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        chat_session_id: str | uuid.UUID,
        actor_id: str,
    ) -> dict[str, Any] | None:
        """Return the active runtime bound to this exact project room and actor."""
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession)
                .where(
                    AgentRuntimeSession.organization_id == _uuid(organization_id),
                    AgentRuntimeSession.project_id == _uuid(project_id),
                    AgentRuntimeSession.chat_session_id == _uuid(chat_session_id),
                    AgentRuntimeSession.actor_id == str(actor_id),
                    AgentRuntimeSession.status.in_(ACTIVE_STATUSES),
                )
                .order_by(AgentRuntimeSession.created_at.desc())
                .limit(1)
            )
            return _row_dict(row) if row is not None else None

    def _transition(
        self,
        public_id: str,
        *,
        allowed: set[str],
        status: str,
        **values: Any,
    ) -> dict[str, Any]:
        with self._sessions() as session:
            row = session.scalar(
                select(AgentRuntimeSession)
                .where(AgentRuntimeSession.public_id == str(public_id))
                .with_for_update()
            )
            if row is None:
                raise LookupError("runtime session not found")
            if row.status not in allowed:
                raise ValueError(f"runtime session cannot transition from {row.status} to {status}")
            row.status = status
            row.updated_at = _now()
            for key, value in values.items():
                setattr(row, key, value)
            session.commit()
            return _row_dict(row)


def _row_dict(row: AgentRuntimeSession) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "public_id": row.public_id,
        "organization_id": str(row.organization_id),
        "project_id": str(row.project_id),
        "repository_id": str(row.repository_id),
        "repository_attachment_id": str(row.repository_attachment_id),
        "chat_session_id": str(row.chat_session_id),
        "project_session_id": str(row.project_session_id) if row.project_session_id else None,
        "selected_chat_session_id": str(row.selected_chat_session_id) if row.selected_chat_session_id else None,
        "actor_id": row.actor_id,
        "actor_slot": row.actor_slot,
        "actor_role": row.actor_role,
        "harness_profile_id": row.harness_profile_id,
        "model_profile_id": row.model_profile_id,
        "provider_base": row.provider_base,
        "provider_connection_version": row.provider_connection_version,
        "catalog_composition_revision": row.catalog_composition_revision,
        "target_fingerprint": row.target_fingerprint,
        "provider_id": row.provider_id,
        "provider_model_id": row.provider_model_id,
        "provider_variant_id": row.provider_variant_id,
        "provider_adapter_id": row.provider_adapter_id,
        "provider_adapter_hash": row.provider_adapter_hash,
        "provider_runtime_profile_id": row.provider_runtime_profile_id,
        "provider_runtime_revision": row.provider_runtime_revision,
        "provider_auth_kind": row.provider_auth_kind,
        "wrapper_pid": row.wrapper_pid,
        "runtime_instance_name": row.runtime_instance_name,
        "status": row.status,
        "failure_code": row.failure_code,
        "failure_detail": row.failure_detail,
        "created_by_user_id": str(row.created_by_user_id),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "stopped_at": row.stopped_at.isoformat() if row.stopped_at else None,
        "socket_connected_at": row.socket_connected_at.isoformat() if row.socket_connected_at else None,
        "socket_last_seen_at": row.socket_last_seen_at.isoformat() if row.socket_last_seen_at else None,
        "socket_disconnected_at": row.socket_disconnected_at.isoformat() if row.socket_disconnected_at else None,
    }


def _connection_token_matches(row: AgentRuntimeSession, token: str) -> bool:
    expected = str(row.connection_token_hash or "")
    presented = str(token or "").strip()
    if not expected or not presented:
        return False
    actual = hashlib.sha256(presented.encode("utf-8")).hexdigest()
    return hmac.compare_digest(expected, actual)
