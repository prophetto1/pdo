"""Cloud-owned inbox, runtime credential, lease/fence and record store.

This module is additive to the validated routine core. It owns the durable
runtime host/registration/credential records, pre-attempt and attempt
idempotency, the single host-claim attempt/lease authority, cloud inbox message
delivery/receipt/action/decision records, and the SSE event cursor store.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Iterable

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    and_,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.agent_definitions_db import AgentDefinition
from app.stores.base import Base
from app.stores.identity_db import ChatSession, Organization, Project
from app.local_runtime_bindings import FOUNDATION_CAPABILITIES

from app.stores.local_runtime_bindings_db import LocalRuntimeBinding, LocalRuntimeEnrollment
from app.stores.routines_db import (
    ProjectRoutineRun,
    ProjectRoutineRunMessage,
    ProjectRoutineRunStage,
    SqlAlchemyRoutineStore,
)

RUNTIME_PROTOCOL_CAPABILITIES = frozenset(FOUNDATION_CAPABILITIES) | frozenset(
    {
        "runtime_claim",
        "runtime_inbox",
        "runtime_peer_send",
        "runtime_receipt_confirm",
        "runtime_action_report",
        "runtime_complete_fail_release",
        "runtime_mcp_proxy",
        "runtime_harness_codex",
        "runtime_harness_hermes",
        "runtime_action_capture_acp",
    }
)


ACCESS_TTL_SECONDS = 15 * 60
REFRESH_TTL_SECONDS = 24 * 60 * 60
HOST_CREDENTIAL_TTL_DAYS = 30
ATTEMPT_LEASE_DEFAULT_SECONDS = 120
ATTEMPT_LEASE_MIN_SECONDS = 30
ATTEMPT_LEASE_MAX_SECONDS = 900
IDEMPOTENCY_RETENTION_DAYS = 7
ACTIVE_REGISTRATION_STATUSES = ("active",)
ACTIVE_LEASE_STATUSES = ("leased", "running")


def _now() -> float:
    return time.time()


def _iso(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value), UTC).isoformat().replace("+00:00", "Z")


def _uuid(value: str | uuid.UUID, field: str = "id") -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise RuntimeProtocolError("invalid_request", f"{field} must be a UUID", 400) from exc


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _secret_hash(value: str) -> str:
    return _sha256(str(value))


def _idem_hash(value: str) -> str:
    return _sha256(str(value))


def _request_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return _sha256(canonical)


def _new_token() -> str:
    return secrets.token_urlsafe(32)


def lock_run_mutation_serialization(session, run_id) -> None:
    """Serialize run-scoped terminal/claim mutations before row locks.

    Terminal completion can lock the run and cancel a ready optional sibling;
    claim can lock attempt/stage then update run. Acquiring this advisory lock
    first gives the same canonical run one serialization point without changing
    the established attempt -> stage -> run row-lock order.
    """
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"routine_run_mutation:{_uuid(run_id, 'run_id')}"},
    )


def _new_public_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


class RuntimeProtocolError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 409,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = int(status_code)
        self.retryable = bool(retryable)
        self.details = details or {}

    def error_body(self) -> dict[str, Any]:
        error: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.details:
            error["details"] = self.details
        return {"error": error}


@dataclass(frozen=True)
class RuntimeAuth:
    registration_id: str
    registration_public_id: str
    host_id: str
    host_public_id: str
    binding_id: str
    binding_public_id: str
    organization_id: str
    project_id: str
    agent_public_id: str
    agent_definition_id: str | None
    room_session_id: str


class RuntimeHost(Base):
    __tablename__ = "runtime_hosts"
    __table_args__ = (
        UniqueConstraint("public_id", name="uq_runtime_hosts_public_id"),
        UniqueConstraint("local_runtime_binding_id", name="uq_runtime_hosts_binding"),
        CheckConstraint("protocol_version = 2", name="ck_runtime_hosts_protocol_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    local_runtime_binding_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("local_runtime_bindings.id", ondelete="CASCADE"), nullable=False
    )
    installation_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    protocol_version: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    credential_expires_at: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class RuntimeRegistration(Base):
    __tablename__ = "runtime_registrations"
    __table_args__ = (
        UniqueConstraint("public_id", name="uq_runtime_registrations_public_id"),
        CheckConstraint("status IN ('active', 'revoked')", name="ck_runtime_registrations_status"),
        Index("ix_runtime_registrations_host", "host_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    host_id: Mapped[uuid.UUID] = mapped_column(Uuid(), ForeignKey("runtime_hosts.id", ondelete="CASCADE"), nullable=False)
    binding_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("local_runtime_bindings.id", ondelete="CASCADE"), nullable=False
    )
    agent_definition_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("agent_definitions.id", ondelete="SET NULL"), nullable=True
    )
    agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    room_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    harness_profile_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    model_profile_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    revoked_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class RuntimeToken(Base):
    __tablename__ = "runtime_tokens"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_runtime_tokens_hash"),
        CheckConstraint("token_type IN ('access', 'refresh')", name="ck_runtime_tokens_type"),
        Index("ix_runtime_tokens_registration", "registration_id", "token_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    registration_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("runtime_registrations.id", ondelete="CASCADE"), nullable=False
    )
    family_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    token_type: Mapped[str] = mapped_column(String(16), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False)
    consumed_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    revoked_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class RuntimeIdempotencyRecord(Base):
    __tablename__ = "runtime_idempotency_records"
    __table_args__ = (
        UniqueConstraint(
            "scope_kind",
            "scope_key",
            "operation",
            "idempotency_key_hash",
            name="uq_runtime_idempotency_scope",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    scope_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(200), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    resource_id: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    fence: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class ProjectRoutineStageAttempt(Base):
    __tablename__ = "project_routine_stage_attempts"
    __table_args__ = (
        UniqueConstraint("run_stage_id", "attempt_number", name="uq_stage_attempts_stage_number"),
        CheckConstraint(
            "status IN ('eligible', 'leased', 'running', 'succeeded', 'failed', 'released', 'expired', 'cancelled')",
            name="ck_stage_attempts_status",
        ),
        CheckConstraint("attempt_number >= 1", name="ck_stage_attempts_number"),
        Index(
            "ix_stage_attempts_claim",
            "organization_id",
            "project_id",
            "agent_public_id",
            "status",
            "created_at",
        ),
        Index("ix_stage_attempts_stage_status", "run_stage_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    routine_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_stage_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("project_routine_run_stages.id", ondelete="CASCADE"), nullable=False
    )
    stage_key: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="eligible")
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    lease_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=120)
    context: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    lease_runtime_registration_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("runtime_registrations.id", ondelete="SET NULL"), nullable=True
    )
    lease_expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    lease_claimed_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    completed_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    started_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    eligible_expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    required_input_deadline_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class RuntimeStreamEvent(Base):
    __tablename__ = "runtime_stream_events"
    __table_args__ = (Index("ix_runtime_stream_events_registration_id", "registration_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger(), primary_key=True, autoincrement=True)
    registration_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("runtime_registrations.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    resource_id: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    payload_ids: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class ProjectRoutineMessageDelivery(Base):
    __tablename__ = "project_routine_message_deliveries"
    __table_args__ = (
        UniqueConstraint("message_id", "recipient_agent_public_id", name="uq_message_deliveries_message_recipient"),
        CheckConstraint("status IN ('pending', 'fetched', 'received', 'failed')", name="ck_message_deliveries_status"),
        Index("ix_message_deliveries_recipient", "run_id", "recipient_agent_public_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    message_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("project_routine_run_messages.id", ondelete="CASCADE"), nullable=False
    )
    recipient_agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    fetched_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    fetch_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    received_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    receipt_basis: Mapped[str | None] = mapped_column(String(24), nullable=True)
    proof_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    fence: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class ProjectRoutineMessageReceipt(Base):
    __tablename__ = "project_routine_message_receipts"
    __table_args__ = (
        UniqueConstraint(
            "message_id",
            "recipient_agent_public_id",
            "attempt_id",
            name="uq_message_receipts_recipient_attempt",
        ),
        CheckConstraint("basis IN ('runtime_confirm', 'turn_evidence')", name="ck_message_receipts_basis"),
        Index("ix_message_receipts_run", "run_id", "recipient_agent_public_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    message_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("project_routine_run_messages.id", ondelete="CASCADE"), nullable=False
    )
    recipient_agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    attempt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("project_routine_stage_attempts.id", ondelete="CASCADE"), nullable=False
    )
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    basis: Mapped[str] = mapped_column(String(24), nullable=False)
    proof_ref: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    runtime_registration_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class ProjectRoutineAction(Base):
    __tablename__ = "project_routine_actions"
    __table_args__ = (
        UniqueConstraint("attempt_id", "action_id", name="uq_actions_attempt_action"),
        CheckConstraint("outcome IN ('succeeded', 'failed', 'denied', 'cancelled')", name="ck_actions_outcome"),
        CheckConstraint(
            "provenance IN ('verified_host_product', 'reported_agent')", name="ck_actions_provenance"
        ),
        Index("ix_actions_run", "run_id", "agent_public_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_stage_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("project_routine_run_stages.id", ondelete="SET NULL"), nullable=True
    )
    attempt_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("project_routine_stage_attempts.id", ondelete="CASCADE"), nullable=False
    )
    fence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    action_id: Mapped[str] = mapped_column(String(160), nullable=False)
    kind: Mapped[str] = mapped_column(String(80), nullable=False)
    tool_call_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    result_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_message_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    provenance: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class ProjectRoutineDecision(Base):
    __tablename__ = "project_routine_decisions"
    __table_args__ = (
        CheckConstraint("actor_kind IN ('human', 'named_role')", name="ck_decisions_actor_kind"),
        Index("ix_decisions_run", "run_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    actor_id: Mapped[str] = mapped_column(String(160), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(80), nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    basis_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("project_routine_decisions.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


def _attempt_dict(row: ProjectRoutineStageAttempt) -> dict[str, Any]:
    return {
        "attempt_id": str(row.id),
        "attempt_number": int(row.attempt_number),
        "fence": int(row.fence),
        "status": row.status,
        "organization_id": str(row.organization_id),
        "project_id": str(row.project_id),
        "routine_id": str(row.routine_id),
        "run_id": str(row.run_id),
        "run_stage_id": str(row.run_stage_id),
        "stage_key": row.stage_key,
        "agent_public_id": row.agent_public_id,
        "lease_seconds": int(row.lease_seconds),
        "lease_runtime_registration_id": (
            str(row.lease_runtime_registration_id) if row.lease_runtime_registration_id else None
        ),
        "lease_expires_at": row.lease_expires_at,
        "lease_claimed_at": row.lease_claimed_at,
        "context": dict(row.context or {}),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "completed_at": row.completed_at,
    }


class SqlAlchemyRuntimeProtocolStore:
    def __init__(self, database_url: str | Engine):
        if isinstance(database_url, Engine):
            self._engine = database_url
        else:
            url = normalize_database_url(database_url)
            if not url:
                raise ValueError("database_url is required")
            self._engine = create_database_engine(url)
        self._sessions = sessionmaker(
            bind=self._engine,
            autoflush=False,
            expire_on_commit=False,
            future=True,
        )

    # ------------------------------------------------------------------
    # Shared auth and idempotency helpers
    # ------------------------------------------------------------------
    def _resolve_org_project(self, session, organization_public_id: str, project_public_id: str):
        org = session.scalar(select(Organization).where(Organization.public_id == str(organization_public_id)))
        if org is None:
            try:
                org = session.get(Organization, uuid.UUID(str(organization_public_id)))
            except (ValueError, TypeError):
                org = None
        if org is None:
            raise RuntimeProtocolError("not_found", "Organization not found", 404)
        project = session.scalar(
            select(Project).where(
                Project.organization_id == org.id,
                Project.project_public_id == str(project_public_id),
            )
        )
        if project is None:
            try:
                candidate = session.get(Project, uuid.UUID(str(project_public_id)))
            except (ValueError, TypeError):
                candidate = None
            if candidate is not None and candidate.organization_id == org.id:
                project = candidate
        if project is None:
            raise RuntimeProtocolError("not_found", "Project not found", 404)
        return org, project

    def _binding_live(self, session, binding_id: uuid.UUID, now: float) -> LocalRuntimeBinding:
        binding = session.scalar(
            select(LocalRuntimeBinding).where(LocalRuntimeBinding.id == binding_id).with_for_update()
        )
        if binding is None or binding.status != "active":
            raise RuntimeProtocolError("scope_denied", "Local runtime binding is revoked or unavailable", 403)
        return binding

    def _host_for_credential(self, session, credential: str, now: float) -> tuple[RuntimeHost, LocalRuntimeBinding]:
        if not str(credential or "").strip():
            raise RuntimeProtocolError("scope_denied", "A host credential is required", 401)
        credential_hash = _secret_hash(credential)
        binding = session.scalar(
            select(LocalRuntimeBinding).where(LocalRuntimeBinding.credential_hash == credential_hash)
        )
        if binding is None or binding.status != "active":
            raise RuntimeProtocolError("scope_denied", "Host credential is invalid or revoked", 401)
        host = session.scalar(
            select(RuntimeHost).where(RuntimeHost.local_runtime_binding_id == binding.id)
        )
        if host is None or host.credential_expires_at <= now:
            raise RuntimeProtocolError("scope_denied", "Host credential is expired or unavailable", 401)
        return host, binding

    def authenticate_host_credential(self, *, host_credential: str, now: float | None = None) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        with self._sessions() as session:
            host, binding = self._host_for_credential(session, host_credential, now)
            return {
                "host_id": str(host.id),
                "host_public_id": host.public_id,
                "local_runtime_binding_id": binding.public_id,
                "organization_id": str(binding.organization_id),
                "project_id": str(binding.project_id),
                "expires_at": _iso(host.credential_expires_at),
            }

    def authenticate_access_token(self, *, access_token: str, now: float | None = None) -> RuntimeAuth:
        now = _now() if now is None else float(now)
        with self._sessions() as session:
            return self._auth_from_access_token(session, access_token, now)

    def _assert_registration_scope_eligible(
        self, session, registration: RuntimeRegistration
    ) -> None:
        project = session.get(Project, registration.project_id)
        if (
            project is None
            or project.organization_id != registration.organization_id
            or project.status != "active"
            or getattr(project, "archived_at", None) is not None
        ):
            raise RuntimeProtocolError("scope_denied", "Project is no longer eligible", 403)
        agent = session.scalar(
            select(AgentDefinition.id).where(
                AgentDefinition.organization_id == registration.organization_id,
                AgentDefinition.project_id == registration.project_id,
                AgentDefinition.public_id == registration.agent_public_id,
                AgentDefinition.lifecycle_state == "published",
            )
        )
        if agent is None:
            raise RuntimeProtocolError("scope_denied", "Project agent is no longer published", 403)
        room = session.get(ChatSession, registration.room_session_id)
        if (
            room is None
            or room.organization_id != registration.organization_id
            or room.project_id != registration.project_id
            or getattr(room, "status", "active") != "active"
        ):
            raise RuntimeProtocolError("scope_denied", "Room is no longer eligible", 403)

    def _auth_from_access_token(self, session, access_token: str, now: float) -> RuntimeAuth:
        if not str(access_token or "").strip():
            raise RuntimeProtocolError("scope_denied", "A runtime access token is required", 401)
        token = session.scalar(
            select(RuntimeToken).where(
                RuntimeToken.token_hash == _secret_hash(access_token),
                RuntimeToken.token_type == "access",
            )
        )
        if (
            token is None
            or token.revoked_at is not None
            or token.consumed_at is not None
            or token.expires_at <= now
        ):
            raise RuntimeProtocolError("scope_denied", "Runtime access token is invalid or expired", 401)
        registration = session.get(RuntimeRegistration, token.registration_id)
        if registration is None or registration.status != "active":
            raise RuntimeProtocolError("scope_denied", "Runtime registration is revoked", 403)
        binding = self._binding_live(session, registration.binding_id, now)
        host = session.get(RuntimeHost, registration.host_id)
        if host is None or host.credential_expires_at <= now:
            raise RuntimeProtocolError("scope_denied", "Runtime host is unavailable", 403)
        self._assert_registration_scope_eligible(session, registration)
        return RuntimeAuth(
            registration_id=str(registration.id),
            registration_public_id=registration.public_id,
            host_id=str(host.id),
            host_public_id=host.public_id,
            binding_id=str(binding.id),
            binding_public_id=binding.public_id,
            organization_id=str(registration.organization_id),
            project_id=str(registration.project_id),
            agent_public_id=registration.agent_public_id,
            agent_definition_id=(
                str(registration.agent_definition_id) if registration.agent_definition_id else None
            ),
            room_session_id=str(registration.room_session_id),
        )

    def _live_registration(
        self,
        session,
        registration_id: str | uuid.UUID,
        now: float,
        *,
        lock: bool = True,
        key_share: bool = False,
    ) -> tuple[RuntimeRegistration, RuntimeHost, LocalRuntimeBinding]:
        query = select(RuntimeRegistration).where(
            RuntimeRegistration.id == _uuid(registration_id, "runtime_registration_id")
        )
        if lock:
            query = query.with_for_update(key_share=True) if key_share else query.with_for_update()
        reg = session.scalar(query)
        if reg is None or reg.status != "active":
            raise RuntimeProtocolError("scope_denied", "Runtime registration is revoked or unavailable", 403)
        binding = self._binding_live(session, reg.binding_id, now)
        host = session.get(RuntimeHost, reg.host_id)
        if host is None or host.credential_expires_at <= now:
            raise RuntimeProtocolError("scope_denied", "Runtime host is unavailable", 403)
        self._assert_registration_scope_eligible(session, reg)
        return reg, host, binding

    def _idem_existing(
        self,
        session,
        *,
        scope_kind: str,
        scope_key: str,
        operation: str,
        idempotency_key: str,
        request_hash: str,
    ) -> RuntimeIdempotencyRecord | None:
        record = session.scalar(
            select(RuntimeIdempotencyRecord)
            .where(
                RuntimeIdempotencyRecord.scope_kind == scope_kind,
                RuntimeIdempotencyRecord.scope_key == scope_key,
                RuntimeIdempotencyRecord.operation == operation,
                RuntimeIdempotencyRecord.idempotency_key_hash == _idem_hash(idempotency_key),
            )
            .with_for_update()
        )
        if record is not None and record.request_hash != request_hash:
            raise RuntimeProtocolError(
                "idempotency_conflict",
                "Idempotency-Key was reused with a different request payload or scope",
                409,
            )
        return record

    def _idem_store(
        self,
        session,
        *,
        scope_kind: str,
        scope_key: str,
        operation: str,
        idempotency_key: str,
        request_hash: str,
        status_code: int,
        response_json: dict[str, Any],
        resource_type: str = "",
        resource_id: str = "",
        attempt_id: uuid.UUID | None = None,
        fence: int | None = None,
        expires_at: float | None = None,
        now: float,
    ) -> None:
        session.add(
            RuntimeIdempotencyRecord(
                scope_kind=scope_kind,
                scope_key=scope_key,
                operation=operation,
                idempotency_key_hash=_idem_hash(idempotency_key),
                request_hash=request_hash,
                status_code=status_code,
                response_json=response_json,
                resource_type=resource_type,
                resource_id=resource_id,
                attempt_id=attempt_id,
                fence=fence,
                created_at=now,
                expires_at=expires_at,
            )
        )

    def _issue_token_pair(
        self,
        session,
        *,
        registration_id: uuid.UUID,
        family_id: uuid.UUID,
        now: float,
        revoke_existing: bool = True,
    ) -> dict[str, Any]:
        if revoke_existing:
            session.execute(
                update(RuntimeToken)
                .where(
                    RuntimeToken.registration_id == registration_id,
                    RuntimeToken.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
        access = _new_token()
        refresh = _new_token()
        access_expires = now + ACCESS_TTL_SECONDS
        refresh_expires = now + REFRESH_TTL_SECONDS
        session.add(
            RuntimeToken(
                registration_id=registration_id,
                family_id=family_id,
                token_type="access",
                token_hash=_secret_hash(access),
                expires_at=access_expires,
                created_at=now,
            )
        )
        session.add(
            RuntimeToken(
                registration_id=registration_id,
                family_id=family_id,
                token_type="refresh",
                token_hash=_secret_hash(refresh),
                expires_at=refresh_expires,
                created_at=now,
            )
        )
        return {
            "access_token": access,
            "refresh_token": refresh,
            "access_expires_at": _iso(access_expires),
            "refresh_expires_at": _iso(refresh_expires),
        }

    # ------------------------------------------------------------------
    # Enrollment and runtime registration
    # ------------------------------------------------------------------
    def enroll_host(
        self,
        *,
        enrollment_secret: str,
        installation_id: str,
        machine_label: str,
        runtime_version: str,
        platform: str,
        capabilities: Iterable[str] | None = None,
        idempotency_key: str,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        now_dt = datetime.fromtimestamp(now, UTC)
        if platform != "windows":
            raise RuntimeProtocolError("invalid_request", "runtime_platform must be windows", 400)
        installation_uuid = _uuid(installation_id, "installation_id")
        caps = tuple(sorted(capabilities)) if capabilities is not None else tuple(sorted(FOUNDATION_CAPABILITIES))
        if not caps or not set(caps).issubset(RUNTIME_PROTOCOL_CAPABILITIES):
            raise RuntimeProtocolError("invalid_request", "capabilities contain unsupported values", 400)
        label = str(machine_label or "").strip()
        version = str(runtime_version or "").strip()
        if not label or len(label) > 160 or not version or len(version) > 64:
            raise RuntimeProtocolError("invalid_request", "machine_label or runtime_version is invalid", 400)
        if not str(idempotency_key or "").strip() or len(str(idempotency_key)) > 200:
            raise RuntimeProtocolError("invalid_request", "Idempotency-Key is required", 400)
        secret_hash = _secret_hash(enrollment_secret)
        request_hash = _request_hash(
            {
                "enrollment_secret_hash": secret_hash,
                "installation_id": str(installation_uuid),
                "machine_label": label,
                "runtime_version": version,
                "platform": platform,
                "capabilities": list(caps),
            }
        )
        with self._sessions() as session:
            try:
                enrollment = session.scalar(
                    select(LocalRuntimeEnrollment)
                    .where(LocalRuntimeEnrollment.secret_hash == secret_hash)
                    .with_for_update()
                )
                if enrollment is None:
                    raise RuntimeProtocolError("enrollment_denied", "enrollment cannot be redeemed", 403)
                scope_key = f"{enrollment.public_id}:{installation_uuid}"
                existing = self._idem_existing(
                    session,
                    scope_kind="enroll",
                    scope_key=scope_key,
                    operation="enroll",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                if existing is not None:
                    host = session.scalar(
                        select(RuntimeHost).where(RuntimeHost.id == _uuid(existing.resource_id))
                    )
                    if host is None:
                        raise RuntimeProtocolError("enrollment_denied", "enrollment host is unavailable", 403)
                    if enrollment.expires_at.timestamp() < now:
                        raise RuntimeProtocolError("enrollment_denied", "enrollment replay window expired", 403)
                    credential = _new_token()
                    binding = session.scalar(
                        select(LocalRuntimeBinding)
                        .where(LocalRuntimeBinding.id == host.local_runtime_binding_id)
                        .with_for_update()
                    )
                    if binding is None or binding.status != "active":
                        raise RuntimeProtocolError("enrollment_denied", "binding is unavailable", 403)
                    binding.credential_hash = _secret_hash(credential)
                    binding.updated_at = now_dt
                    host.updated_at = now
                    session.commit()
                    org_row = session.get(Organization, enrollment.organization_id)
                    project_row = session.get(Project, enrollment.project_id)
                    return {
                        "host_id": str(host.id),
                        "host_public_id": host.public_id,
                        "local_runtime_binding_id": binding.public_id,
                        "organization_public_id": org_row.public_id if org_row is not None else "",
                        "project_public_id": project_row.project_public_id if project_row is not None else "",
                        "host_credential": credential,
                        "host_credential_expires_at": _iso(host.credential_expires_at),
                        "server_time": _iso(now),
                    }
                if enrollment.consumed_at is not None or enrollment.expires_at.timestamp() <= now:
                    raise RuntimeProtocolError("enrollment_denied", "enrollment cannot be redeemed", 403)
                credential = _new_token()
                credential_hash = _secret_hash(credential)
                binding = LocalRuntimeBinding(
                    public_id=_new_public_id("lrb"),
                    organization_id=enrollment.organization_id,
                    project_id=enrollment.project_id,
                    created_by_user_id=enrollment.created_by_user_id,
                    installation_id=installation_uuid,
                    machine_label=label,
                    runtime_platform="windows",
                    runtime_version=version,
                    protocol_version=1,
                    credential_hash=credential_hash,
                    capabilities=list(caps),
                    status="active",
                    last_accepted_client_sequence=0,
                    next_server_sequence=1,
                    last_acknowledged_server_sequence=0,
                    created_at=now_dt,
                    updated_at=now_dt,
                )
                session.add(binding)
                session.flush()
                host = RuntimeHost(
                    public_id=_new_public_id("rth"),
                    organization_id=enrollment.organization_id,
                    project_id=enrollment.project_id,
                    local_runtime_binding_id=binding.id,
                    installation_id=installation_uuid,
                    protocol_version=2,
                    credential_expires_at=now + HOST_CREDENTIAL_TTL_DAYS * 86400,
                    created_at=now,
                    updated_at=now,
                )
                session.add(host)
                session.flush()
                enrollment.consumed_at = now_dt
                enrollment.updated_at = now_dt
                self._idem_store(
                    session,
                    scope_kind="enroll",
                    scope_key=scope_key,
                    operation="enroll",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    status_code=201,
                    response_json={
                        "host_id": str(host.id),
                        "host_public_id": host.public_id,
                        "local_runtime_binding_id": binding.public_id,
                        "organization_public_id": (
                            session.get(Organization, enrollment.organization_id).public_id
                            if session.get(Organization, enrollment.organization_id) is not None else ""
                        ),
                        "project_public_id": (
                            session.get(Project, enrollment.project_id).project_public_id
                            if session.get(Project, enrollment.project_id) is not None else ""
                        ),
                    },
                    resource_type="runtime_host",
                    resource_id=str(host.id),
                    expires_at=enrollment.expires_at.timestamp(),
                    now=now,
                )
                session.commit()
                org_row = session.get(Organization, enrollment.organization_id)
                project_row = session.get(Project, enrollment.project_id)
                return {
                    "host_id": str(host.id),
                    "host_public_id": host.public_id,
                    "local_runtime_binding_id": binding.public_id,
                    "organization_public_id": org_row.public_id if org_row is not None else "",
                    "project_public_id": project_row.project_public_id if project_row is not None else "",
                    "host_credential": credential,
                    "host_credential_expires_at": _iso(host.credential_expires_at),
                    "server_time": _iso(now),
                }
            except IntegrityError as exc:
                session.rollback()
                raise RuntimeProtocolError("enrollment_denied", "enrollment cannot be redeemed", 403) from exc
            except RuntimeProtocolError:
                session.rollback()
                raise

    def register_runtime(
        self,
        *,
        host_credential: str,
        organization_public_id: str,
        project_public_id: str,
        agent_public_id: str,
        room_session_id: str,
        harness_profile_id: str = "",
        model_profile_id: str | None = None,
        capabilities: Iterable[str] | None = None,
        idempotency_key: str,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        if not str(idempotency_key or "").strip() or len(str(idempotency_key)) > 200:
            raise RuntimeProtocolError("invalid_request", "Idempotency-Key is required", 400)
        room_uuid = _uuid(room_session_id, "room_session_id")
        fingerprint = _request_hash(
            {
                "organization_public_id": str(organization_public_id),
                "project_public_id": str(project_public_id),
                "agent_public_id": str(agent_public_id),
                "room_session_id": str(room_uuid),
                "harness_profile_id": str(harness_profile_id or ""),
                "model_profile_id": model_profile_id,
                "capabilities": sorted(capabilities) if capabilities is not None else None,
            }
        )
        with self._sessions() as session:
            try:
                host, binding = self._host_for_credential(session, host_credential, now)
                org, project = self._resolve_org_project(session, organization_public_id, project_public_id)
                if binding.organization_id != org.id or binding.project_id != project.id:
                    raise RuntimeProtocolError("scope_denied", "Host credential does not belong to this project", 403)
                room = session.get(ChatSession, room_uuid)
                if room is None or room.organization_id != org.id or room.project_id != project.id:
                    raise RuntimeProtocolError("scope_denied", "Room is outside the authorized project scope", 403)
                agent = session.scalar(
                    select(AgentDefinition).where(
                        AgentDefinition.organization_id == org.id,
                        AgentDefinition.project_id == project.id,
                        AgentDefinition.public_id == str(agent_public_id),
                        AgentDefinition.lifecycle_state == "published",
                    )
                )
                if agent is None:
                    raise RuntimeProtocolError("agent_unavailable", "Project agent is not published", 409)
                scope_key = host.public_id
                existing_idem = self._idem_existing(
                    session,
                    scope_kind="register",
                    scope_key=scope_key,
                    operation="register",
                    idempotency_key=idempotency_key,
                    request_hash=fingerprint,
                )
                if existing_idem is not None:
                    reg = session.scalar(
                        select(RuntimeRegistration)
                        .where(RuntimeRegistration.id == _uuid(existing_idem.resource_id))
                        .with_for_update()
                    )
                    if reg is None or reg.status != "active":
                        raise RuntimeProtocolError("scope_denied", "Runtime registration is revoked", 403)
                    tokens = self._issue_token_pair(
                        session, registration_id=reg.id, family_id=uuid.uuid4(), now=now, revoke_existing=True
                    )
                    session.commit()
                    return {
                        "runtime_registration_id": str(reg.id),
                        "runtime_registration_public_id": reg.public_id,
                        **tokens,
                        "server_time": _iso(now),
                    }
                active = session.scalar(
                    select(RuntimeRegistration).where(
                        RuntimeRegistration.organization_id == org.id,
                        RuntimeRegistration.project_id == project.id,
                        RuntimeRegistration.agent_public_id == agent.public_id,
                        RuntimeRegistration.status == "active",
                    )
                )
                if active is not None:
                    raise RuntimeProtocolError("runtime_active", "This agent already has a live runtime registration", 409)
                reg = RuntimeRegistration(
                    public_id=_new_public_id("rtreg"),
                    organization_id=org.id,
                    project_id=project.id,
                    host_id=host.id,
                    binding_id=binding.id,
                    agent_definition_id=agent.id,
                    agent_public_id=agent.public_id,
                    room_session_id=room_uuid,
                    harness_profile_id=str(harness_profile_id or ""),
                    model_profile_id=model_profile_id,
                    status="active",
                    created_at=now,
                    updated_at=now,
                )
                session.add(reg)
                session.flush()
                tokens = self._issue_token_pair(
                    session, registration_id=reg.id, family_id=uuid.uuid4(), now=now, revoke_existing=False
                )
                self._idem_store(
                    session,
                    scope_kind="register",
                    scope_key=scope_key,
                    operation="register",
                    idempotency_key=idempotency_key,
                    request_hash=fingerprint,
                    status_code=201,
                    response_json={
                        "runtime_registration_id": str(reg.id),
                        "runtime_registration_public_id": reg.public_id,
                    },
                    resource_type="runtime_registration",
                    resource_id=str(reg.id),
                    expires_at=now + IDEMPOTENCY_RETENTION_DAYS * 86400,
                    now=now,
                )
                session.commit()
                return {
                    "runtime_registration_id": str(reg.id),
                    "runtime_registration_public_id": reg.public_id,
                    **tokens,
                    "server_time": _iso(now),
                }
            except IntegrityError as exc:
                session.rollback()
                raise RuntimeProtocolError("runtime_active", "A live runtime registration already exists", 409) from exc
            except RuntimeProtocolError:
                session.rollback()
                raise

    def refresh_registration(
        self,
        *,
        runtime_registration_id: str,
        refresh_token: str,
        idempotency_key: str,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        if not str(idempotency_key or "").strip() or len(str(idempotency_key)) > 200:
            raise RuntimeProtocolError("invalid_request", "Idempotency-Key is required", 400)
        reg_uuid = _uuid(runtime_registration_id, "runtime_registration_id")
        token = None
        with self._sessions() as session:
            try:
                token = session.scalar(
                    select(RuntimeToken).where(
                        RuntimeToken.token_hash == _secret_hash(refresh_token),
                        RuntimeToken.token_type == "refresh",
                    )
                )
                if token is None or token.registration_id != reg_uuid:
                    raise RuntimeProtocolError("invalid_refresh", "Refresh token is invalid", 401)
                scope_key = f"{reg_uuid}:{token.id}"
                request_hash = _request_hash(
                    {"registration_id": str(reg_uuid), "refresh_token_hash": token.token_hash, "key": _idem_hash(idempotency_key)}
                )
                existing = self._idem_existing(
                    session,
                    scope_kind="refresh",
                    scope_key=scope_key,
                    operation="refresh",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                reg = session.scalar(
                    select(RuntimeRegistration).where(RuntimeRegistration.id == reg_uuid).with_for_update()
                )
                if reg is None or reg.status != "active":
                    raise RuntimeProtocolError("scope_denied", "Runtime registration is revoked", 403)
                self._binding_live(session, reg.binding_id, now)
                if existing is not None:
                    tokens = self._issue_token_pair(
                        session,
                        registration_id=reg.id,
                        family_id=token.family_id,
                        now=now,
                        revoke_existing=True,
                    )
                    session.commit()
                    return {"runtime_registration_id": str(reg.id), **tokens, "server_time": _iso(now)}
                if token.consumed_at is not None or token.revoked_at is not None:
                    # Refresh-token reuse with a different idempotency key: revoke family/registration.
                    reg.status = "revoked"
                    reg.revoked_at = now
                    reg.updated_at = now
                    session.execute(
                        update(RuntimeToken)
                        .where(RuntimeToken.registration_id == reg.id, RuntimeToken.revoked_at.is_(None))
                        .values(revoked_at=now)
                    )
                    session.commit()
                    raise RuntimeProtocolError("invalid_refresh", "Refresh token was already consumed", 401)
                if token.expires_at <= now:
                    raise RuntimeProtocolError("invalid_refresh", "Refresh token is expired", 401)
                token.consumed_at = now
                tokens = self._issue_token_pair(
                    session,
                    registration_id=reg.id,
                    family_id=token.family_id,
                    now=now,
                    revoke_existing=True,
                )
                self._idem_store(
                    session,
                    scope_kind="refresh",
                    scope_key=scope_key,
                    operation="refresh",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    status_code=200,
                    response_json={"runtime_registration_id": str(reg.id)},
                    resource_type="runtime_registration",
                    resource_id=str(reg.id),
                    expires_at=now + REFRESH_TTL_SECONDS,
                    now=now,
                )
                session.commit()
                return {"runtime_registration_id": str(reg.id), **tokens, "server_time": _iso(now)}
            except IntegrityError as exc:
                session.rollback()
                raise RuntimeProtocolError("idempotency_conflict", "Refresh replay conflict", 409) from exc
            except RuntimeProtocolError:
                session.rollback()
                raise

    def revoke_registration(self, *, runtime_registration_id: str, now: float | None = None) -> None:
        now = _now() if now is None else float(now)
        with self._sessions() as session:
            reg = session.scalar(
                select(RuntimeRegistration)
                .where(RuntimeRegistration.id == _uuid(runtime_registration_id))
                .with_for_update()
            )
            if reg is None:
                raise RuntimeProtocolError("not_found", "Runtime registration not found", 404)
            reg.status = "revoked"
            reg.revoked_at = now
            reg.updated_at = now
            session.execute(
                update(RuntimeToken)
                .where(RuntimeToken.registration_id == reg.id, RuntimeToken.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            session.commit()

    # ------------------------------------------------------------------
    # Durable attempt publication, claim, heartbeat and validation
    # ------------------------------------------------------------------
    def publish_stage_attempt(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        run_id: str | uuid.UUID,
        run_stage_id: str | uuid.UUID,
        context: dict[str, Any],
        agent_public_id: str | None = None,
        required_inputs: list[dict[str, Any]] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        org_uuid = _uuid(organization_id, "organization_id")
        project_uuid = _uuid(project_id, "project_id")
        run_uuid = _uuid(run_id, "run_id")
        stage_uuid = _uuid(run_stage_id, "run_stage_id")
        with self._sessions() as session:
            try:
                stage_row = session.execute(
                    text(
                        "SELECT id, run_id, routine_id, stage_key, stage_snapshot, status, "
                        "current_attempt_id, next_attempt_number FROM project_routine_run_stages "
                        "WHERE id=:stage_id AND organization_id=:org AND project_id=:project AND run_id=:run "
                        "FOR UPDATE"
                    ),
                    {"stage_id": stage_uuid, "org": org_uuid, "project": project_uuid, "run": run_uuid},
                ).mappings().first()
                if stage_row is None:
                    raise RuntimeProtocolError("not_found", "Routine run stage not found", 404)
                if stage_row["status"] in ("completed", "failed", "cancelled", "skipped"):
                    raise RuntimeProtocolError("run_terminal", "Routine run stage is terminal", 409)
                current_id = stage_row.get("current_attempt_id")
                if current_id is not None:
                    current = session.get(ProjectRoutineStageAttempt, current_id)
                    if current is not None and current.status in ("eligible", "leased", "running"):
                        return _attempt_dict(current)
                snapshot = dict(stage_row.get("stage_snapshot") or {})
                resolved_agent = str(agent_public_id or snapshot.get("agent_public_id") or "")
                if not resolved_agent:
                    raise RuntimeProtocolError("invalid_request", "Stage has no agent identity", 400)
                attempt_number = int(stage_row.get("next_attempt_number") or 1)
                attempt_context = dict(context or {})
                if required_inputs is not None:
                    attempt_context["required_inputs"] = list(required_inputs)
                else:
                    attempt_context.setdefault("required_inputs", [])
                attempt = ProjectRoutineStageAttempt(
                    organization_id=org_uuid,
                    project_id=project_uuid,
                    run_id=run_uuid,
                    routine_id=stage_row["routine_id"],
                    run_stage_id=stage_uuid,
                    stage_key=stage_row["stage_key"],
                    agent_public_id=resolved_agent,
                    attempt_number=attempt_number,
                    status="eligible",
                    fence=0,
                    lease_seconds=ATTEMPT_LEASE_DEFAULT_SECONDS,
                    context=attempt_context,
                    created_at=now,
                    updated_at=now,
                )
                session.add(attempt)
                session.flush()
                session.execute(
                    text(
                        "UPDATE project_routine_run_stages SET current_attempt_id=:attempt_id, "
                        "next_attempt_number=:next_number, required_inputs=CAST(:required AS jsonb), "
                        "updated_at=:now WHERE id=:stage_id"
                    ),
                    {
                        "attempt_id": attempt.id,
                        "next_number": attempt_number + 1,
                        "required": json.dumps(attempt_context.get("required_inputs") or []),
                        "now": now,
                        "stage_id": stage_uuid,
                    },
                )
                session.commit()
                return _attempt_dict(attempt)
            except RuntimeProtocolError:
                session.rollback()
                raise

    def _validate_attempt_mutation(
        self, session, auth: RuntimeAuth, attempt_id: str | uuid.UUID, fence: int, now: float
    ) -> tuple[ProjectRoutineStageAttempt, dict[str, Any]]:
        # Resolve and lock the live registration/binding inside the same
        # transaction as the mutation so revocation between route auth and
        # write cannot slip through. Use FOR NO KEY UPDATE on the registration:
        # it still serializes revoke/claim mutations (FOR UPDATE), while
        # allowing the recipient registration's FK KEY SHARE checks during
        # reciprocal sends. Lock order: registration -> binding -> attempt ->
        # run stage, matching claim_attempt.
        live_reg, _host, live_binding = self._live_registration(
            session, auth.registration_id, now, lock=True, key_share=True
        )
        if (
            str(live_reg.id) != auth.registration_id
            or str(live_reg.organization_id) != auth.organization_id
            or str(live_reg.project_id) != auth.project_id
            or live_reg.agent_public_id != auth.agent_public_id
            or str(live_reg.room_session_id) != auth.room_session_id
            or str(live_binding.id) != auth.binding_id
        ):
            raise RuntimeProtocolError("scope_denied", "Runtime authorization is stale or mismatched", 403)
        attempt = session.scalar(
            select(ProjectRoutineStageAttempt)
            .where(ProjectRoutineStageAttempt.id == _uuid(attempt_id, "attempt_id"))
            .with_for_update()
        )
        if (
            attempt is None
            or str(attempt.organization_id) != auth.organization_id
            or str(attempt.project_id) != auth.project_id
            or attempt.agent_public_id != auth.agent_public_id
        ):
            raise RuntimeProtocolError("not_found", "Attempt not found in this runtime scope", 404)
        run = session.get(ProjectRoutineRun, attempt.run_id)
        if (
            run is None
            or str(run.organization_id) != auth.organization_id
            or str(run.project_id) != auth.project_id
            or str(run.target_chat_session_id) != auth.room_session_id
        ):
            raise RuntimeProtocolError("scope_denied", "Attempt is outside the registration's declared room", 403)
        if run.status not in ("queued", "running", "waiting"):
            raise RuntimeProtocolError("run_terminal", "Routine run is no longer active", 409)
        if attempt.status not in ACTIVE_LEASE_STATUSES or attempt.lease_runtime_registration_id is None:
            raise RuntimeProtocolError("stale_attempt", "Attempt lease is not active", 409)
        if str(attempt.lease_runtime_registration_id) != auth.registration_id or int(attempt.fence) != int(fence):
            raise RuntimeProtocolError("stale_attempt", "Attempt fence is stale", 409)
        if attempt.lease_expires_at is None or attempt.lease_expires_at <= now:
            raise RuntimeProtocolError("stale_attempt", "Attempt lease has expired", 409)
        stage = session.execute(
            text(
                "SELECT lease_fence, lease_runtime_registration_id, lease_expires_at "
                "FROM project_routine_run_stages WHERE id=:stage_id FOR UPDATE"
            ),
            {"stage_id": attempt.run_stage_id},
        ).mappings().first()
        if (
            stage is None
            or int(stage["lease_fence"] or 0) != int(fence)
            or str(stage["lease_runtime_registration_id"]) != auth.registration_id
            or stage["lease_expires_at"] is None
            or float(stage["lease_expires_at"]) <= now
        ):
            raise RuntimeProtocolError("stale_attempt", "Attempt lease is stale", 409)
        return attempt, dict(stage)

    def _attempt_idem_existing(
        self,
        session,
        *,
        attempt: ProjectRoutineStageAttempt,
        fence: int,
        operation: str,
        idempotency_key: str,
        request_hash: str,
    ) -> RuntimeIdempotencyRecord | None:
        scope_key = f"{attempt.organization_id}:{attempt.project_id}:{attempt.id}:{fence}"
        return self._idem_existing(
            session,
            scope_kind="attempt",
            scope_key=scope_key,
            operation=operation,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )

    def _attempt_idem_store(
        self,
        session,
        *,
        attempt: ProjectRoutineStageAttempt,
        fence: int,
        operation: str,
        idempotency_key: str,
        request_hash: str,
        response_json: dict[str, Any],
        resource_type: str = "",
        resource_id: str = "",
        status_code: int = 200,
        now: float,
    ) -> None:
        scope_key = f"{attempt.organization_id}:{attempt.project_id}:{attempt.id}:{fence}"
        self._idem_store(
            session,
            scope_kind="attempt",
            scope_key=scope_key,
            operation=operation,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            status_code=status_code,
            response_json=response_json,
            resource_type=resource_type,
            resource_id=resource_id,
            attempt_id=attempt.id,
            fence=fence,
            expires_at=now + IDEMPOTENCY_RETENTION_DAYS * 86400,
            now=now,
        )

    def claim_attempt(
        self,
        *,
        runtime_registration_id: str | uuid.UUID,
        lease_seconds: int = ATTEMPT_LEASE_DEFAULT_SECONDS,
        idempotency_key: str,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        now = _now() if now is None else float(now)
        if not str(idempotency_key or "").strip() or len(str(idempotency_key)) > 200:
            raise RuntimeProtocolError("invalid_request", "Idempotency-Key is required", 400)
        try:
            lease_seconds = int(lease_seconds)
        except (TypeError, ValueError) as exc:
            raise RuntimeProtocolError("invalid_request", "lease_seconds must be an integer", 400) from exc
        if lease_seconds < ATTEMPT_LEASE_MIN_SECONDS or lease_seconds > ATTEMPT_LEASE_MAX_SECONDS:
            raise RuntimeProtocolError("invalid_request", "lease_seconds is outside the allowed range", 400)
        reg_uuid = _uuid(runtime_registration_id, "runtime_registration_id")
        request_hash = _request_hash({"lease_seconds": lease_seconds})
        with self._sessions() as session:
            try:
                reg, _host, _binding = self._live_registration(session, reg_uuid, now)
                scope_key = str(reg.id)

                def _idem_lookup():
                    return self._idem_existing(
                        session,
                        scope_kind="claim",
                        scope_key=scope_key,
                        operation="claim",
                        idempotency_key=idempotency_key,
                        request_hash=request_hash,
                    )

                def _candidate_query(*, lock: bool, run_id: uuid.UUID | None = None):
                    query = (
                        select(ProjectRoutineStageAttempt)
                        .join(
                            ProjectRoutineRun,
                            and_(
                                ProjectRoutineRun.id == ProjectRoutineStageAttempt.run_id,
                                ProjectRoutineRun.organization_id == ProjectRoutineStageAttempt.organization_id,
                                ProjectRoutineRun.project_id == ProjectRoutineStageAttempt.project_id,
                                ProjectRoutineRun.target_chat_session_id == reg.room_session_id,
                            ),
                        )
                        .where(
                            ProjectRoutineStageAttempt.organization_id == reg.organization_id,
                            ProjectRoutineStageAttempt.project_id == reg.project_id,
                            ProjectRoutineStageAttempt.agent_public_id == reg.agent_public_id,
                            ProjectRoutineRun.status.in_(("queued", "running", "waiting")),
                            or_(
                                and_(
                                    ProjectRoutineStageAttempt.status == "eligible",
                                    or_(
                                        ProjectRoutineStageAttempt.eligible_expires_at.is_(None),
                                        ProjectRoutineStageAttempt.eligible_expires_at > now,
                                    ),
                                ),
                                and_(
                                    ProjectRoutineStageAttempt.status.in_(ACTIVE_LEASE_STATUSES),
                                    ProjectRoutineStageAttempt.lease_expires_at <= now,
                                ),
                            ),
                        )
                        .order_by(
                            ProjectRoutineStageAttempt.created_at.asc(),
                            ProjectRoutineStageAttempt.attempt_number.asc(),
                        )
                        .limit(1)
                    )
                    if run_id is not None:
                        query = query.where(ProjectRoutineRun.id == run_id)
                    return query.with_for_update(skip_locked=True) if lock else query

                # Resolve the canonical run before taking any run-scoped locks.
                replay_preview = _idem_lookup()
                target_run_id = None
                if replay_preview is not None and replay_preview.attempt_id is not None:
                    replay_attempt = session.get(ProjectRoutineStageAttempt, replay_preview.attempt_id)
                    if replay_attempt is not None:
                        target_run_id = replay_attempt.run_id
                if target_run_id is None:
                    candidate_preview = session.scalar(_candidate_query(lock=False))
                    if candidate_preview is not None:
                        target_run_id = candidate_preview.run_id
                if target_run_id is None:
                    # No candidate or replay target: still lock the registration
                    # before deciding idle vs busy so a concurrent claim on
                    # another run cannot be missed.
                    locked_reg, _host, _binding = self._live_registration(
                        session, reg_uuid, now, lock=True, key_share=True
                    )
                    if str(locked_reg.id) != scope_key:
                        raise RuntimeProtocolError("scope_denied", "Runtime registration changed", 403)
                    reg = locked_reg
                    existing = _idem_lookup()
                    if existing is not None:
                        raise RuntimeProtocolError("stale_attempt", "Claimed attempt lease is stale", 409)
                    busy = session.scalar(
                        select(ProjectRoutineStageAttempt.id).where(
                            ProjectRoutineStageAttempt.lease_runtime_registration_id == reg.id,
                            ProjectRoutineStageAttempt.status.in_(ACTIVE_LEASE_STATUSES),
                            ProjectRoutineStageAttempt.lease_expires_at.is_not(None),
                            ProjectRoutineStageAttempt.lease_expires_at > now,
                        )
                    )
                    if busy is not None:
                        raise RuntimeProtocolError("runtime_busy", "Runtime is already executing for this agent", 409)
                    session.commit()
                    return None

                # Established order: run advisory -> registration -> attempt/stage.
                # Different runs are not serialized with each other, so the live
                # registration and busy/idempotency checks must be revalidated
                # under the registration lock after waiting for this run.
                lock_run_mutation_serialization(session, target_run_id)
                locked_reg, _host, _binding = self._live_registration(
                    session, reg_uuid, now, lock=True, key_share=True
                )
                if str(locked_reg.id) != scope_key:
                    raise RuntimeProtocolError("scope_denied", "Runtime registration changed", 403)
                reg = locked_reg
                existing = _idem_lookup()
                if existing is not None:
                    attempt = session.get(ProjectRoutineStageAttempt, existing.attempt_id)
                    if (
                        attempt is None
                        or existing.fence is None
                        or int(existing.fence) != int(attempt.fence)
                        or attempt.lease_runtime_registration_id != reg.id
                        or attempt.status not in ACTIVE_LEASE_STATUSES
                        or attempt.lease_expires_at is None
                        or attempt.lease_expires_at <= now
                    ):
                        raise RuntimeProtocolError("stale_attempt", "Claimed attempt lease is stale", 409)
                    envelope = _attempt_dict(attempt)
                    envelope["lease_seconds"] = int(attempt.lease_seconds)
                    session.commit()
                    return envelope
                busy = session.scalar(
                    select(ProjectRoutineStageAttempt.id).where(
                        ProjectRoutineStageAttempt.lease_runtime_registration_id == reg.id,
                        ProjectRoutineStageAttempt.status.in_(ACTIVE_LEASE_STATUSES),
                        ProjectRoutineStageAttempt.lease_expires_at.is_not(None),
                        ProjectRoutineStageAttempt.lease_expires_at > now,
                    )
                )
                if busy is not None:
                    raise RuntimeProtocolError("runtime_busy", "Runtime is already executing for this agent", 409)
                candidate = session.scalar(_candidate_query(lock=True, run_id=target_run_id))
                if candidate is None:
                    session.commit()
                    return None
                stage = session.execute(
                    text(
                        "SELECT lease_fence FROM project_routine_run_stages WHERE id=:stage_id FOR UPDATE"
                    ),
                    {"stage_id": candidate.run_stage_id},
                ).mappings().first()
                if stage is None:
                    raise RuntimeProtocolError("not_found", "Run stage not found", 404)
                new_fence = int(stage["lease_fence"] or 0) + 1
                lease_expires = now + lease_seconds
                candidate.status = "running"
                candidate.fence = new_fence
                candidate.lease_seconds = lease_seconds
                candidate.lease_runtime_registration_id = reg.id
                candidate.lease_expires_at = lease_expires
                candidate.lease_claimed_at = now
                candidate.started_at = candidate.started_at if candidate.started_at is not None else now
                required_rules = list((candidate.context or {}).get("required_inputs") or [])
                if required_rules:
                    timeouts = [
                        int(rule.get("timeout_seconds") or 300)
                        for rule in required_rules
                        if isinstance(rule, dict)
                    ]
                    if timeouts:
                        candidate.required_input_deadline_at = float(candidate.started_at) + min(timeouts)
                candidate.updated_at = now
                session.execute(
                    text(
                        "UPDATE project_routine_run_stages SET lease_fence=:fence, "
                        "lease_runtime_registration_id=:reg, lease_expires_at=:expires, "
                        "lease_claimed_at=:now, current_attempt_id=:attempt_id, status='running', "
                        "waiting_reason='', updated_at=:now WHERE id=:stage_id"
                    ),
                    {
                        "fence": new_fence,
                        "reg": reg.id,
                        "expires": lease_expires,
                        "now": now,
                        "attempt_id": candidate.id,
                        "stage_id": candidate.run_stage_id,
                    },
                )
                session.execute(
                    text(
                        "UPDATE project_routine_runs SET status='running', "
                        "started_at=COALESCE(started_at, :now), updated_at=:now "
                        "WHERE id=:run_id AND organization_id=:org AND project_id=:project "
                        "AND status IN ('queued', 'running', 'waiting')"
                    ),
                    {
                        "now": now,
                        "run_id": candidate.run_id,
                        "org": candidate.organization_id,
                        "project": candidate.project_id,
                    },
                )
                envelope = _attempt_dict(candidate)
                envelope["lease_expires_at"] = lease_expires
                envelope["lease_claimed_at"] = now
                envelope["runtime_registration_id"] = str(reg.id)
                self._idem_store(
                    session,
                    scope_kind="claim",
                    scope_key=scope_key,
                    operation="claim",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    status_code=200,
                    response_json=envelope,
                    resource_type="stage_attempt",
                    resource_id=str(candidate.id),
                    attempt_id=candidate.id,
                    fence=new_fence,
                    expires_at=now + IDEMPOTENCY_RETENTION_DAYS * 86400,
                    now=now,
                )
                session.commit()
                return envelope
            except RuntimeProtocolError:
                session.rollback()
                raise

    def heartbeat_attempt(
        self,
        *,
        auth: RuntimeAuth,
        attempt_id: str | uuid.UUID,
        fence: int,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        with self._sessions() as session:
            try:
                attempt, _stage = self._validate_attempt_mutation(session, auth, attempt_id, fence, now)
                new_expiry = now + int(attempt.lease_seconds)
                attempt.lease_expires_at = new_expiry
                attempt.updated_at = now
                session.execute(
                    text(
                        "UPDATE project_routine_run_stages SET lease_expires_at=:expires, updated_at=:now "
                        "WHERE id=:stage_id"
                    ),
                    {"expires": new_expiry, "now": now, "stage_id": attempt.run_stage_id},
                )
                session.commit()
                result = _attempt_dict(attempt)
                result["lease_expires_at"] = new_expiry
                return result
            except RuntimeProtocolError:
                session.rollback()
                raise

    # ------------------------------------------------------------------
    # Attempt fail/release terminal routes
    # ------------------------------------------------------------------
    def complete_attempt(
        self,
        *,
        auth: RuntimeAuth,
        attempt_id: str | uuid.UUID,
        fence: int,
        idempotency_key: str,
        content: str,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        if not str(idempotency_key or "").strip() or len(str(idempotency_key)) > 200:
            raise RuntimeProtocolError("invalid_request", "Idempotency-Key is required", 400)
        if not isinstance(content, str):
            raise RuntimeProtocolError("invalid_request", "Stage result content must be text", 400)
        request_hash = _request_hash({"fence": int(fence), "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest()})
        with self._sessions() as session:
            try:
                attempt, run, stage, existing = self._lock_terminal_attempt(
                    session, auth, attempt_id, fence, now, "complete", idempotency_key, request_hash
                )
                if existing is not None:
                    return dict(existing.response_json)
                attempt, _stage = self._validate_attempt_mutation(session, auth, attempt_id, fence, now)
                missing = self.required_inputs_missing(session, attempt)
                if missing:
                    missing_deadlines = [
                        float(attempt.started_at) + int(rule.get("timeout_seconds") or 300)
                        for rule in missing
                        if isinstance(rule, dict) and attempt.started_at is not None
                    ]
                    response_deadline = min(missing_deadlines) if missing_deadlines else None
                    raise RuntimeProtocolError(
                        "required_inputs_missing",
                        "Required peer input is not received",
                        409,
                        retryable=True,
                        details={
                            "missing": missing,
                            "required_input_deadline_at": response_deadline,
                        },
                    )
                expected_agent = str((stage.stage_snapshot or {}).get("agent_public_id") or attempt.agent_public_id)
                attempt_number = int(attempt.attempt_number)
                stage.attempt = attempt_number
                routine_store = SqlAlchemyRoutineStore(self._engine)
                outcome = routine_store.apply_complete_flow_stage_in_session(
                    session,
                    stage=stage,
                    run=run,
                    content=content,
                    expected_agent=expected_agent,
                    attempt_number=attempt_number,
                    reply_sequence=None,
                    chat_message_id=None,
                    now=now,
                )
                if outcome is None:
                    raise RuntimeProtocolError(
                        "completion_conflict",
                        "Stage result is invalid for this stage or was already completed",
                        409,
                    )
                attempt.status = "succeeded"
                attempt.updated_at = now
                attempt.completed_at = now
                response = {
                    "attempt_id": str(attempt.id),
                    "attempt_number": attempt_number,
                    "fence": int(fence),
                    "status": "succeeded",
                    "completed_at": now,
                    "artifact_id": outcome["artifact_id"],
                    "handoff_id": outcome["handoff_id"],
                    "terminal_result": outcome["terminal_result"],
                    "run_status": outcome["run"].get("status"),
                }
                self._attempt_idem_store(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="complete",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response_json=response,
                    resource_type="stage_attempt",
                    resource_id=str(attempt.id),
                    now=now,
                )
                session.commit()
                return response
            except RuntimeProtocolError:
                session.rollback()
                raise

    def _lock_terminal_attempt(self, session, auth: RuntimeAuth, attempt_id, fence, now, operation, idempotency_key, request_hash):
        attempt_uuid = _uuid(attempt_id, "attempt_id")
        run_id = session.scalar(
            select(ProjectRoutineStageAttempt.run_id).where(
                ProjectRoutineStageAttempt.id == attempt_uuid,
                ProjectRoutineStageAttempt.organization_id == auth.organization_id,
                ProjectRoutineStageAttempt.project_id == auth.project_id,
                ProjectRoutineStageAttempt.agent_public_id == auth.agent_public_id,
            )
        )
        if run_id is not None:
            lock_run_mutation_serialization(session, run_id)
        live_reg, _host, live_binding = self._live_registration(
            session, auth.registration_id, now, lock=True, key_share=True
        )
        if (
            str(live_reg.id) != auth.registration_id
            or str(live_reg.organization_id) != auth.organization_id
            or str(live_reg.project_id) != auth.project_id
            or live_reg.agent_public_id != auth.agent_public_id
            or str(live_reg.room_session_id) != auth.room_session_id
            or str(live_binding.id) != auth.binding_id
        ):
            raise RuntimeProtocolError("scope_denied", "Runtime authorization is stale or mismatched", 403)
        attempt = session.scalar(
            select(ProjectRoutineStageAttempt)
            .where(ProjectRoutineStageAttempt.id == _uuid(attempt_id, "attempt_id"))
            .with_for_update()
        )
        if (
            attempt is None
            or str(attempt.organization_id) != auth.organization_id
            or str(attempt.project_id) != auth.project_id
            or attempt.agent_public_id != auth.agent_public_id
        ):
            raise RuntimeProtocolError("not_found", "Attempt not found in this runtime scope", 404)
        stage = session.scalar(
            select(ProjectRoutineRunStage)
            .where(ProjectRoutineRunStage.id == attempt.run_stage_id)
            .with_for_update()
        )
        run = session.scalar(
            select(ProjectRoutineRun)
            .where(ProjectRoutineRun.id == attempt.run_id)
            .with_for_update()
        )
        if (
            stage is None
            or run is None
            or str(run.organization_id) != auth.organization_id
            or str(run.project_id) != auth.project_id
            or str(run.target_chat_session_id) != auth.room_session_id
        ):
            raise RuntimeProtocolError("scope_denied", "Attempt is outside the registration's declared room", 403)
        if (
            int(attempt.fence) != int(fence)
            or attempt.lease_runtime_registration_id is None
            or str(attempt.lease_runtime_registration_id) != auth.registration_id
        ):
            if int(attempt.fence) != int(fence):
                raise RuntimeProtocolError("stale_attempt", "Attempt fence is stale", 409)
            raise RuntimeProtocolError("scope_denied", "Attempt is not owned by this runtime registration", 403)
        existing = self._attempt_idem_existing(
            session,
            attempt=attempt,
            fence=fence,
            operation=operation,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        return attempt, run, stage, existing

    def fail_attempt(
        self,
        *,
        auth: RuntimeAuth,
        attempt_id: str | uuid.UUID,
        fence: int,
        idempotency_key: str,
        code: str,
        message: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        if not str(idempotency_key or "").strip() or len(str(idempotency_key)) > 200:
            raise RuntimeProtocolError("invalid_request", "Idempotency-Key is required", 400)
        if not str(code or "").strip():
            raise RuntimeProtocolError("invalid_request", "Failure code is required", 400)
        request_hash = _request_hash({"code": str(code)[:80], "message": str(message or "")[:4000]})
        with self._sessions() as session:
            try:
                attempt, run, stage, existing = self._lock_terminal_attempt(
                    session, auth, attempt_id, fence, now, "fail", idempotency_key, request_hash
                )
                if existing is not None:
                    return dict(existing.response_json)
                attempt, _stage = self._validate_attempt_mutation(session, auth, attempt_id, fence, now)
                # Synchronize stage.attempt to the durable attempt number so the
                # shared fail policy applies the same retry/backoff rule.
                stage.attempt = max(int(stage.attempt or 0), int(attempt.attempt_number))
                routine_store = SqlAlchemyRoutineStore(self._engine)
                outcome = routine_store.apply_fail_flow_stage_in_session(
                    session,
                    stage=stage,
                    run=run,
                    code=code,
                    message=message,
                    now=now,
                    actor_kind="agent",
                    actor_id="runtime_host",
                )
                attempt.status = "failed"
                attempt.updated_at = now
                attempt.completed_at = now
                response = {
                    "attempt_id": str(attempt.id),
                    "attempt_number": int(attempt.attempt_number),
                    "fence": int(fence),
                    "status": "failed",
                    "error_code": str(code)[:80],
                    "error": str(message or "")[:4000],
                    "completed_at": now,
                    "retry_scheduled": bool(outcome.get("retry_scheduled")),
                    "run_status": outcome.get("status"),
                    "stage_status": stage.status,
                }
                self._attempt_idem_store(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="fail",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response_json=response,
                    resource_type="stage_attempt",
                    resource_id=str(attempt.id),
                    now=now,
                )
                session.commit()
                return response
            except RuntimeProtocolError:
                session.rollback()
                raise

    def release_attempt(
        self,
        *,
        auth: RuntimeAuth,
        attempt_id: str | uuid.UUID,
        fence: int,
        idempotency_key: str,
        reason: str = "",
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        if not str(idempotency_key or "").strip() or len(str(idempotency_key)) > 200:
            raise RuntimeProtocolError("invalid_request", "Idempotency-Key is required", 400)
        request_hash = _request_hash({"reason": str(reason or "")[:400]})
        with self._sessions() as session:
            try:
                attempt, _run, _stage, existing = self._lock_terminal_attempt(
                    session, auth, attempt_id, fence, now, "release", idempotency_key, request_hash
                )
                if existing is not None:
                    return dict(existing.response_json)
                attempt, _stage = self._validate_attempt_mutation(session, auth, attempt_id, fence, now)
                attempt.status = "released"
                attempt.updated_at = now
                attempt.completed_at = now
                session.execute(
                    text(
                        "UPDATE project_routine_run_stages SET status='waiting', waiting_reason='released', "
                        "lease_runtime_registration_id=NULL, lease_expires_at=NULL, updated_at=:now "
                        "WHERE id=:stage_id"
                    ),
                    {"now": now, "stage_id": attempt.run_stage_id},
                )
                response = {
                    "attempt_id": str(attempt.id),
                    "attempt_number": int(attempt.attempt_number),
                    "fence": int(fence),
                    "status": "released",
                    "reason": str(reason or "")[:400],
                    "released_at": now,
                }
                self._attempt_idem_store(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="release",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response_json=response,
                    resource_type="stage_attempt",
                    resource_id=str(attempt.id),
                    now=now,
                )
                session.commit()
                return response
            except RuntimeProtocolError:
                session.rollback()
                raise

    # ------------------------------------------------------------------
    # Inbox, receipts, actions, decisions and required inputs
    # ------------------------------------------------------------------
    def read_inbox(
        self,
        *,
        auth: RuntimeAuth,
        attempt_id: str | uuid.UUID,
        fence: int,
        idempotency_key: str,
        after_cursor: str | None = None,
        limit: int = 50,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        limit = max(1, min(int(limit), 100))
        request_hash = _request_hash({"after_cursor": after_cursor, "limit": limit})
        with self._sessions() as session:
            try:
                attempt, _stage = self._validate_attempt_mutation(session, auth, attempt_id, fence, now)
                existing = self._attempt_idem_existing(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="read_inbox",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                if existing is not None:
                    return dict(existing.response_json)
                params: dict[str, Any] = {
                    "run_id": attempt.run_id,
                    "agent": auth.agent_public_id,
                    "limit": limit,
                }
                conditions = ["run_id = :run_id", "recipient_agent_public_id = :agent"]
                if after_cursor:
                    cursor_uuid = _uuid(after_cursor, "after_cursor")
                    cursor = session.execute(
                        text(
                            "SELECT id, run_id, created_at, inbox_sequence "
                            "FROM project_routine_run_messages WHERE id=:id"
                        ),
                        {"id": cursor_uuid},
                    ).mappings().first()
                    if cursor is None or cursor["run_id"] != attempt.run_id:
                        raise RuntimeProtocolError("not_found", "Inbox cursor is not in this run", 404)
                    params["cursor_id"] = cursor["id"]
                    if cursor["inbox_sequence"] is not None:
                        conditions.append("inbox_sequence IS NOT NULL")
                        conditions.append(
                            "(inbox_sequence > :cursor_seq OR (inbox_sequence = :cursor_seq AND id > :cursor_id))"
                        )
                        params["cursor_seq"] = int(cursor["inbox_sequence"])
                    else:
                        conditions.append("inbox_sequence IS NULL")
                        conditions.append(
                            "(created_at > :cursor_created OR (created_at = :cursor_created AND id > :cursor_id))"
                        )
                        params["cursor_created"] = float(cursor["created_at"])
                rows = session.execute(
                    text(
                        "SELECT id, run_id, sender_agent_public_id, recipient_agent_public_id, "
                        "content, created_at, ams_message_id, metadata, inbox_sequence "
                        "FROM project_routine_run_messages WHERE "
                        + " AND ".join(conditions)
                        + " ORDER BY inbox_sequence ASC NULLS LAST, id ASC LIMIT :limit"
                    ),
                    params,
                ).mappings().all()
                response_messages: list[dict[str, Any]] = []
                last_cursor: str | None = after_cursor
                for message in rows:
                    message_uuid = message["id"]
                    delivery = session.scalar(
                        select(ProjectRoutineMessageDelivery)
                        .where(
                            ProjectRoutineMessageDelivery.message_id == message_uuid,
                            ProjectRoutineMessageDelivery.recipient_agent_public_id == auth.agent_public_id,
                        )
                        .with_for_update()
                    )
                    if delivery is None:
                        delivery = ProjectRoutineMessageDelivery(
                            organization_id=attempt.organization_id,
                            project_id=attempt.project_id,
                            run_id=attempt.run_id,
                            message_id=message_uuid,
                            recipient_agent_public_id=auth.agent_public_id,
                            status="fetched",
                            fetched_at=now,
                            fetch_count=1,
                            attempt_id=attempt.id,
                            fence=fence,
                            created_at=now,
                            updated_at=now,
                        )
                        session.add(delivery)
                        session.flush()
                    else:
                        delivery.fetched_at = now
                        delivery.fetch_count = int(delivery.fetch_count or 0) + 1
                        delivery.attempt_id = attempt.id
                        delivery.fence = fence
                        delivery.updated_at = now
                        if delivery.status != "received":
                            delivery.status = "fetched"
                    response_messages.append(
                        {
                            "message_id": str(message_uuid),
                            "run_id": str(message["run_id"]),
                            "sender_agent_public_id": message["sender_agent_public_id"],
                            "recipient_agent_public_id": message["recipient_agent_public_id"],
                            "content": message["content"],
                            "created_at": message["created_at"],
                            "ams_message_id": message["ams_message_id"],
                            "metadata": dict(message["metadata"] or {}),
                            "inbox_sequence": (
                                int(message["inbox_sequence"]) if message["inbox_sequence"] is not None else None
                            ),
                            "delivery_status": delivery.status,
                            "fetched_at": delivery.fetched_at,
                            "fetch_count": int(delivery.fetch_count or 0),
                            "received_at": delivery.received_at,
                        }
                    )
                    last_cursor = str(message_uuid)
                response = {
                    "messages": response_messages,
                    "cursor": last_cursor,
                    "fetched_at": now,
                }
                self._attempt_idem_store(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="read_inbox",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response_json=response,
                    resource_type="inbox",
                    resource_id=str(attempt.id),
                    now=now,
                )
                session.commit()
                return response
            except RuntimeProtocolError:
                session.rollback()
                raise

    def send_peer_message(
        self,
        *,
        auth: RuntimeAuth,
        attempt_id: str | uuid.UUID,
        fence: int,
        idempotency_key: str,
        recipient_agent_public_id: str,
        content: str,
        ams_message_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        recipient = str(recipient_agent_public_id or "").strip()
        text_content = str(content or "")
        if not recipient or not text_content.strip() or len(text_content) > 100_000:
            raise RuntimeProtocolError("invalid_request", "Recipient and non-empty content are required", 400)
        if len(str(idempotency_key or "").strip()) > 200 or not str(idempotency_key or "").strip():
            raise RuntimeProtocolError("invalid_request", "Idempotency-Key is required", 400)
        request_hash = _request_hash(
            {
                "recipient_agent_public_id": recipient,
                "content": text_content,
                "ams_message_id": ams_message_id,
                "metadata": metadata or {},
            }
        )
        with self._sessions() as session:
            try:
                attempt, _stage = self._validate_attempt_mutation(session, auth, attempt_id, fence, now)
                existing = self._attempt_idem_existing(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="send_message",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                if existing is not None:
                    return dict(existing.response_json)
                participants = {
                    str(row[0])
                    for row in session.execute(
                        text(
                            "SELECT DISTINCT stage_snapshot->>'agent_public_id' "
                            "FROM project_routine_run_stages WHERE run_id=:run_id"
                        ),
                        {"run_id": attempt.run_id},
                    ).all()
                    if row[0]
                }
                if recipient not in participants:
                    raise RuntimeProtocolError(
                        "scope_denied", "Recipient agent is not a participant in this run", 403
                    )
                message_id = uuid.uuid4()
                internal_key = "runtime:" + _sha256(f"{attempt.id}:{fence}:{idempotency_key}")[:48]
                inbox_sequence = session.execute(
                    text(
                        "UPDATE project_routine_runs SET inbox_sequence = COALESCE(inbox_sequence, 0) + 1 "
                        "WHERE id=:run_id AND organization_id=:org AND project_id=:project "
                        "RETURNING inbox_sequence"
                    ),
                    {"run_id": attempt.run_id, "org": attempt.organization_id, "project": attempt.project_id},
                ).scalar_one_or_none()
                if inbox_sequence is None:
                    raise RuntimeProtocolError("not_found", "Routine run not found", 404)
                message_row = session.execute(
                    text(
                        "INSERT INTO project_routine_run_messages "
                        "(id, organization_id, project_id, run_id, run_stage_id, phase_key, stage_key, "
                        "sender_kind, sender_agent_public_id, sender_user_id, recipient_kind, "
                        "recipient_agent_public_id, recipient_stage_key, visibility, content, "
                        "chat_session_id, chat_message_id, chat_sequence, idempotency_key, created_at, "
                        "attempt_id, fence, ams_message_id, metadata, inbox_sequence) VALUES "
                        "(:id, :org, :project, :run_id, :stage_id, NULL, :stage_key, 'agent', :sender, NULL, "
                        "'agent', :recipient, NULL, 'run', :content, NULL, NULL, NULL, :idem, :now, "
                        ":attempt_id, :fence, :ams, CAST(:metadata AS jsonb), :inbox_sequence) "
                        "RETURNING id, created_at, inbox_sequence"
                    ),
                    {
                        "id": message_id,
                        "org": attempt.organization_id,
                        "project": attempt.project_id,
                        "run_id": attempt.run_id,
                        "stage_id": attempt.run_stage_id,
                        "stage_key": attempt.stage_key,
                        "sender": auth.agent_public_id,
                        "recipient": recipient,
                        "content": text_content,
                        "idem": internal_key,
                        "now": now,
                        "attempt_id": attempt.id,
                        "fence": fence,
                        "ams": ams_message_id,
                        "metadata": json.dumps(metadata or {}),
                        "inbox_sequence": int(inbox_sequence),
                    },
                ).mappings().one()
                delivery = ProjectRoutineMessageDelivery(
                    organization_id=attempt.organization_id,
                    project_id=attempt.project_id,
                    run_id=attempt.run_id,
                    message_id=message_id,
                    recipient_agent_public_id=recipient,
                    status="pending",
                    fetch_count=0,
                    created_at=now,
                    updated_at=now,
                )
                session.add(delivery)
                session.flush()
                response = {
                    "message_id": str(message_id),
                    "run_id": str(attempt.run_id),
                    "sender_agent_public_id": auth.agent_public_id,
                    "recipient_agent_public_id": recipient,
                    "delivery_id": str(delivery.id),
                    "ams_message_id": ams_message_id,
                    "inbox_sequence": int(message_row["inbox_sequence"]),
                    "created_at": message_row["created_at"],
                }
                self._attempt_idem_store(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="send_message",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response_json=response,
                    resource_type="message",
                    resource_id=str(message_id),
                    status_code=201,
                    now=now,
                )
                self.append_stream_event_in_session(
                    session,
                    organization_id=attempt.organization_id,
                    project_id=attempt.project_id,
                    agent_public_id=recipient,
                    room_session_id=str(
                        session.get(ProjectRoutineRun, attempt.run_id).target_chat_session_id
                    ),
                    event_type="peer.message",
                    resource_type="message",
                    resource_id=str(message_id),
                    payload_ids={"run_id": str(attempt.run_id), "message_id": str(message_id)},
                    now=now,
                )
                session.commit()
                return response
            except RuntimeProtocolError:
                session.rollback()
                raise

    def confirm_receipt(
        self,
        *,
        auth: RuntimeAuth,
        attempt_id: str | uuid.UUID,
        fence: int,
        idempotency_key: str,
        message_id: str,
        basis: str,
        proof_ref: str,
        context: dict[str, Any],
        recipient_agent_public_id: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        if basis not in ("runtime_confirm", "turn_evidence"):
            raise RuntimeProtocolError("invalid_request", "Receipt basis is unsupported", 400)
        if not str(proof_ref or "").strip():
            raise RuntimeProtocolError("invalid_request", "Receipt proof_ref is required", 400)
        if not str(idempotency_key or "").strip() or len(str(idempotency_key)) > 200:
            raise RuntimeProtocolError("invalid_request", "Idempotency-Key is required", 400)
        recipient = str(recipient_agent_public_id or auth.agent_public_id)
        if recipient != auth.agent_public_id:
            raise RuntimeProtocolError("scope_denied", "Receipt recipient must match the active agent", 403)
        message_uuid = _uuid(message_id, "message_id")
        request_hash = _request_hash(
            {
                "message_id": str(message_uuid),
                "recipient_agent_public_id": recipient,
                "basis": basis,
                "proof_ref": str(proof_ref),
                "context": context or {},
            }
        )
        with self._sessions() as session:
            try:
                attempt, _stage = self._validate_attempt_mutation(session, auth, attempt_id, fence, now)
                existing_idem = self._attempt_idem_existing(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="receipt",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                if existing_idem is not None:
                    return dict(existing_idem.response_json)
                message = session.get(ProjectRoutineRunMessage, message_uuid)
                if message is None or message.run_id != attempt.run_id:
                    raise RuntimeProtocolError("not_found", "Message not found in this run", 404)
                if message.recipient_agent_public_id != recipient:
                    raise RuntimeProtocolError("scope_denied", "Message is not addressed to this agent", 403)
                content_hash = _sha256(message.content)
                receipt_context = dict(context or {})
                expected_context = {
                    "attempt_id": str(attempt.id),
                    "run_stage_id": str(attempt.run_stage_id),
                    "stage_key": attempt.stage_key,
                    "agent_public_id": attempt.agent_public_id,
                    "content_sha256": content_hash,
                }
                if any(str(receipt_context.get(key) or "") != value for key, value in expected_context.items()):
                    raise RuntimeProtocolError(
                        "receipt_context_mismatch",
                        "Receipt does not match the full message content and active attempt context",
                        409,
                    )
                existing_receipt = session.scalar(
                    select(ProjectRoutineMessageReceipt)
                    .where(
                        ProjectRoutineMessageReceipt.message_id == message_uuid,
                        ProjectRoutineMessageReceipt.recipient_agent_public_id == recipient,
                        ProjectRoutineMessageReceipt.attempt_id == attempt.id,
                    )
                    .with_for_update()
                )
                if existing_receipt is not None:
                    response = self._receipt_dict(existing_receipt)
                    self._attempt_idem_store(
                        session,
                        attempt=attempt,
                        fence=fence,
                        operation="receipt",
                        idempotency_key=idempotency_key,
                        request_hash=request_hash,
                        response_json=response,
                        resource_type="receipt",
                        resource_id=str(existing_receipt.id),
                        now=now,
                    )
                    session.commit()
                    return response
                receipt = ProjectRoutineMessageReceipt(
                    organization_id=attempt.organization_id,
                    project_id=attempt.project_id,
                    run_id=attempt.run_id,
                    message_id=message_uuid,
                    recipient_agent_public_id=recipient,
                    attempt_id=attempt.id,
                    fence=fence,
                    basis=basis,
                    proof_ref=str(proof_ref),
                    context=receipt_context,
                    runtime_registration_id=uuid.UUID(auth.registration_id),
                    created_at=now,
                )
                session.add(receipt)
                session.flush()
                delivery = session.scalar(
                    select(ProjectRoutineMessageDelivery)
                    .where(
                        ProjectRoutineMessageDelivery.message_id == message_uuid,
                        ProjectRoutineMessageDelivery.recipient_agent_public_id == recipient,
                    )
                    .with_for_update()
                )
                if delivery is None:
                    delivery = ProjectRoutineMessageDelivery(
                        organization_id=attempt.organization_id,
                        project_id=attempt.project_id,
                        run_id=attempt.run_id,
                        message_id=message_uuid,
                        recipient_agent_public_id=recipient,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(delivery)
                delivery.status = "received"
                delivery.received_at = now
                delivery.receipt_basis = basis
                delivery.proof_ref = str(proof_ref)
                delivery.attempt_id = attempt.id
                delivery.fence = fence
                delivery.updated_at = now
                response = self._receipt_dict(receipt)
                self._attempt_idem_store(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="receipt",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response_json=response,
                    resource_type="receipt",
                    resource_id=str(receipt.id),
                    status_code=201,
                    now=now,
                )
                session.commit()
                return response
            except IntegrityError as exc:
                session.rollback()
                raise RuntimeProtocolError("receipt_conflict", "Receipt already exists for this recipient and attempt", 409) from exc
            except RuntimeProtocolError:
                session.rollback()
                raise

    def _receipt_dict(self, receipt: ProjectRoutineMessageReceipt) -> dict[str, Any]:
        return {
            "receipt_id": str(receipt.id),
            "message_id": str(receipt.message_id),
            "recipient_agent_public_id": receipt.recipient_agent_public_id,
            "attempt_id": str(receipt.attempt_id),
            "fence": int(receipt.fence),
            "basis": receipt.basis,
            "proof_ref": receipt.proof_ref,
            "received_at": receipt.created_at,
        }

    def record_action(
        self,
        *,
        auth: RuntimeAuth,
        attempt_id: str | uuid.UUID,
        fence: int,
        idempotency_key: str,
        action_id: str,
        kind: str,
        tool_call_id: str | None = None,
        outcome: str,
        result_ref: str | None = None,
        failure_reason: str | None = None,
        input_message_ids: list[str] | None = None,
        provenance: str = "reported_agent",
        evidence: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        if outcome not in ("succeeded", "failed", "denied", "cancelled"):
            raise RuntimeProtocolError("invalid_request", "Action outcome is unsupported", 400)
        if provenance not in ("verified_host_product", "reported_agent"):
            raise RuntimeProtocolError("invalid_request", "Action provenance is unsupported", 400)
        if outcome == "succeeded" and not str(result_ref or "").strip():
            raise RuntimeProtocolError("invalid_request", "Successful action requires result_ref", 400)
        if outcome in ("failed", "denied") and not str(failure_reason or "").strip():
            raise RuntimeProtocolError("invalid_request", "Failed/denied action requires failure_reason", 400)
        if not str(action_id or "").strip() or not str(kind or "").strip():
            raise RuntimeProtocolError("invalid_request", "action_id and kind are required", 400)
        if not str(idempotency_key or "").strip() or len(str(idempotency_key)) > 200:
            raise RuntimeProtocolError("invalid_request", "Idempotency-Key is required", 400)
        input_ids = [str(value) for value in (input_message_ids or [])]
        request_hash = _request_hash(
            {
                "action_id": action_id,
                "kind": kind,
                "tool_call_id": tool_call_id,
                "outcome": outcome,
                "result_ref": result_ref,
                "failure_reason": failure_reason,
                "input_message_ids": input_ids,
                "provenance": provenance,
                "evidence": evidence or {},
            }
        )
        with self._sessions() as session:
            try:
                attempt, _stage = self._validate_attempt_mutation(session, auth, attempt_id, fence, now)
                existing = self._attempt_idem_existing(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="action",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                )
                if existing is not None:
                    return dict(existing.response_json)
                for message_id in input_ids:
                    msg = session.get(ProjectRoutineRunMessage, _uuid(message_id, "input_message_id"))
                    if msg is None or msg.run_id != attempt.run_id:
                        raise RuntimeProtocolError("not_found", "Action input message is not in this run", 404)
                duplicate = session.scalar(
                    select(ProjectRoutineAction).where(
                        ProjectRoutineAction.attempt_id == attempt.id,
                        ProjectRoutineAction.action_id == str(action_id),
                    )
                )
                if duplicate is not None:
                    raise RuntimeProtocolError("idempotency_conflict", "Action id already exists for this attempt", 409)
                action = ProjectRoutineAction(
                    organization_id=attempt.organization_id,
                    project_id=attempt.project_id,
                    run_id=attempt.run_id,
                    run_stage_id=attempt.run_stage_id,
                    attempt_id=attempt.id,
                    fence=fence,
                    agent_public_id=auth.agent_public_id,
                    action_id=str(action_id),
                    kind=str(kind),
                    tool_call_id=tool_call_id,
                    outcome=outcome,
                    result_ref=result_ref,
                    failure_reason=failure_reason,
                    input_message_ids=input_ids,
                    provenance=provenance,
                    evidence=evidence or {},
                    created_at=now,
                )
                session.add(action)
                session.flush()
                response = {
                    "action_record_id": str(action.id),
                    "action_id": action.action_id,
                    "run_id": str(action.run_id),
                    "attempt_id": str(action.attempt_id),
                    "outcome": action.outcome,
                    "provenance": action.provenance,
                    "result_ref": action.result_ref,
                    "failure_reason": action.failure_reason,
                    "input_message_ids": list(action.input_message_ids or []),
                    "created_at": action.created_at,
                }
                self._attempt_idem_store(
                    session,
                    attempt=attempt,
                    fence=fence,
                    operation="action",
                    idempotency_key=idempotency_key,
                    request_hash=request_hash,
                    response_json=response,
                    resource_type="action",
                    resource_id=str(action.id),
                    status_code=201,
                    now=now,
                )
                session.commit()
                return response
            except RuntimeProtocolError:
                session.rollback()
                raise

    def record_decision(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        routine_id: str | uuid.UUID,
        run_id: str | uuid.UUID,
        actor_kind: str,
        actor_user_id: str | uuid.UUID | None,
        actor_id: str,
        actor_role: str,
        outcome: str,
        basis_refs: list[dict[str, Any]] | None = None,
        supersedes_id: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        if actor_kind not in ("human", "named_role"):
            raise RuntimeProtocolError("invalid_request", "actor_kind is unsupported", 400)
        if not str(actor_id or "").strip() or not str(actor_role or "").strip() or not str(outcome or "").strip():
            raise RuntimeProtocolError("invalid_request", "Actor and outcome are required", 400)
        org_uuid = _uuid(organization_id, "organization_id")
        project_uuid = _uuid(project_id, "project_id")
        routine_uuid = _uuid(routine_id, "routine_id")
        run_uuid = _uuid(run_id, "run_id")
        with self._sessions() as session:
            try:
                run = session.get(ProjectRoutineRun, run_uuid)
                if (
                    run is None
                    or run.organization_id != org_uuid
                    or run.project_id != project_uuid
                    or run.routine_id != routine_uuid
                ):
                    raise RuntimeProtocolError("not_found", "Routine run not found in this scope", 404)
                supersedes_uuid = _uuid(supersedes_id, "supersedes_id") if supersedes_id else None
                if supersedes_uuid is not None:
                    prior = session.get(ProjectRoutineDecision, supersedes_uuid)
                    if prior is None or prior.run_id != run_uuid:
                        raise RuntimeProtocolError("not_found", "Superseded decision is not in this run", 404)
                decision = ProjectRoutineDecision(
                    organization_id=org_uuid,
                    project_id=project_uuid,
                    run_id=run_uuid,
                    actor_kind=actor_kind,
                    actor_user_id=_uuid(actor_user_id, "actor_user_id") if actor_user_id else None,
                    actor_id=str(actor_id),
                    actor_role=str(actor_role),
                    outcome=str(outcome),
                    basis_refs=list(basis_refs or []),
                    supersedes_id=supersedes_uuid,
                    created_at=now,
                )
                session.add(decision)
                session.commit()
                return {
                    "decision_id": str(decision.id),
                    "run_id": str(decision.run_id),
                    "actor_kind": decision.actor_kind,
                    "actor_id": decision.actor_id,
                    "actor_role": decision.actor_role,
                    "outcome": decision.outcome,
                    "basis_refs": list(decision.basis_refs or []),
                    "supersedes_id": str(decision.supersedes_id) if decision.supersedes_id else None,
                    "created_at": decision.created_at,
                }
            except RuntimeProtocolError:
                session.rollback()
                raise

    def required_inputs_missing(self, session, attempt: ProjectRoutineStageAttempt) -> list[dict[str, Any]]:
        rules = list((attempt.context or {}).get("required_inputs") or [])
        if not rules:
            return []
        missing: list[dict[str, Any]] = []
        started_at = attempt.started_at
        receipts = session.scalars(
            select(ProjectRoutineMessageReceipt).where(
                ProjectRoutineMessageReceipt.attempt_id == attempt.id,
                ProjectRoutineMessageReceipt.recipient_agent_public_id == attempt.agent_public_id,
            )
        ).all()
        actions = session.scalars(
            select(ProjectRoutineAction).where(ProjectRoutineAction.attempt_id == attempt.id)
        ).all()
        for rule in rules:
            if not isinstance(rule, dict):
                missing.append({"rule": rule, "reason": "invalid_rule"})
                continue
            sender = str(rule.get("from_agent_public_id") or "")
            marker = str(rule.get("marker") or "")
            if not sender and not marker:
                missing.append({**rule, "reason": "invalid_rule"})
                continue
            if started_at is None:
                missing.append({**rule, "reason": "no_received_peer_message"})
                continue
            matched = False
            prestart_only = False
            unacted = False
            received_no_action = False
            overdue = False
            rule_timeout = rule.get("timeout_seconds")
            rule_timeout = int(rule_timeout) if isinstance(rule_timeout, int) and rule_timeout > 0 else 300
            rule_deadline = float(started_at) + rule_timeout
            for receipt in receipts:
                message = session.get(ProjectRoutineRunMessage, receipt.message_id)
                if message is None:
                    continue
                if sender and message.sender_agent_public_id != sender:
                    continue
                if marker and marker not in (message.content or ""):
                    continue
                if rule.get("required_after_stage_start", True) and float(message.created_at) < float(started_at):
                    prestart_only = True
                    continue
                if float(receipt.created_at) > rule_deadline:
                    overdue = True
                    continue
                linked_actions = [
                    action
                    for action in actions
                    if str(message.id) in {str(value) for value in (action.input_message_ids or [])}
                ]
                on_time_actions = [action for action in linked_actions if float(action.created_at) <= rule_deadline]
                if any(action.outcome == "succeeded" and bool(action.result_ref) for action in on_time_actions):
                    matched = True
                    break
                if linked_actions:
                    overdue = overdue or not on_time_actions
                    unacted = True
                else:
                    received_no_action = True
            if matched:
                continue
            if overdue:
                reason = "received_after_deadline"
            elif unacted:
                reason = "causal_action_unsuccessful"
            elif received_no_action:
                reason = "not_acted_on"
            elif prestart_only:
                reason = "received_before_stage_start"
            else:
                reason = "no_received_peer_message"
            missing.append({**rule, "reason": reason})
        return missing

    def check_required_inputs(
        self,
        *,
        auth: RuntimeAuth,
        attempt_id: str | uuid.UUID,
        fence: int,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        with self._sessions() as session:
            attempt, _stage = self._validate_attempt_mutation(session, auth, attempt_id, fence, now)
            missing = self.required_inputs_missing(session, attempt)
            return {"satisfied": not missing, "missing": missing}

    # ------------------------------------------------------------------
    # Stream events and live checks
    # ------------------------------------------------------------------
    def _lock_stream_registration(self, session, registration_id: uuid.UUID) -> None:
        """Serialize same-registration publishers until commit.

        The advisory transaction lock is held through commit, so sequence IDs
        allocated by the BIGSERIAL column are committed in ID order for every
        publisher of the same registration. Callers acquire these locks in
        sorted registration-id order when publishing for multiple registrations.
        """
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"runtime_stream:{registration_id}"},
        )

    def append_stream_event_in_session(
        self,
        session,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        agent_public_id: str,
        room_session_id: str | uuid.UUID,
        event_type: str,
        resource_type: str = "",
        resource_id: str = "",
        payload_ids: dict[str, Any] | None = None,
        now: float,
    ) -> None:
        room_uuid = _uuid(room_session_id, "room_session_id")
        registrations = session.scalars(
            select(RuntimeRegistration).where(
                RuntimeRegistration.organization_id == organization_id,
                RuntimeRegistration.project_id == project_id,
                RuntimeRegistration.agent_public_id == agent_public_id,
                RuntimeRegistration.room_session_id == room_uuid,
                RuntimeRegistration.status == "active",
            )
        ).all()
        ordered = sorted(registrations, key=lambda row: str(row.id))
        for reg in ordered:
            self._lock_stream_registration(session, reg.id)
        for reg in ordered:
            session.add(
                RuntimeStreamEvent(
                    registration_id=reg.id,
                    event_type=event_type,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    payload_ids=dict(payload_ids or {}),
                    created_at=now,
                )
            )

    def append_stream_event(
        self,
        *,
        registration_id: str | uuid.UUID,
        event_type: str,
        resource_type: str = "",
        resource_id: str = "",
        payload_ids: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = _now() if now is None else float(now)
        reg_uuid = _uuid(registration_id, "registration_id")
        with self._sessions() as session:
            reg, _host, _binding = self._live_registration(session, reg_uuid, now, lock=False)
            self._lock_stream_registration(session, reg.id)
            event = RuntimeStreamEvent(
                registration_id=reg.id,
                event_type=event_type,
                resource_type=resource_type,
                resource_id=resource_id,
                payload_ids=dict(payload_ids or {}),
                created_at=now,
            )
            session.add(event)
            session.commit()
            return {
                "id": int(event.id),
                "event": event.event_type,
                "resource_type": event.resource_type,
                "resource_id": event.resource_id,
                "payload_ids": dict(event.payload_ids or {}),
                "created_at": event.created_at,
            }

    def list_stream_events(
        self,
        *,
        registration_id: str | uuid.UUID,
        after_id: int = 0,
        limit: int = 100,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        now = _now() if now is None else float(now)
        reg_uuid = _uuid(registration_id, "registration_id")
        limit = max(1, min(int(limit), 200))
        with self._sessions() as session:
            reg, _host, _binding = self._live_registration(session, reg_uuid, now, lock=False)
            events = session.scalars(
                select(RuntimeStreamEvent)
                .where(
                    RuntimeStreamEvent.registration_id == reg.id,
                    RuntimeStreamEvent.id > int(after_id),
                )
                .order_by(RuntimeStreamEvent.id.asc())
                .limit(limit)
            ).all()
            return [
                {
                    "id": int(event.id),
                    "event": event.event_type,
                    "resource_type": event.resource_type,
                    "resource_id": event.resource_id,
                    "payload_ids": dict(event.payload_ids or {}),
                    "created_at": event.created_at,
                }
                for event in events
            ]

    def registration_live(self, *, registration_id: str | uuid.UUID, now: float | None = None) -> bool:
        now = _now() if now is None else float(now)
        try:
            with self._sessions() as session:
                reg = session.get(RuntimeRegistration, _uuid(registration_id, "registration_id"))
                if reg is None or reg.status != "active":
                    return False
                binding = session.get(LocalRuntimeBinding, reg.binding_id)
                host = session.get(RuntimeHost, reg.host_id)
                if not (
                    binding is not None
                    and binding.status == "active"
                    and host is not None
                    and host.credential_expires_at > now
                ):
                    return False
                self._assert_registration_scope_eligible(session, reg)
                return True
        except RuntimeProtocolError:
            return False

    def poll_stream_events(
        self,
        *,
        registration_id: str | uuid.UUID,
        access_token: str,
        after_id: int = 0,
        limit: int = 100,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """One bounded poll/check for SSE: validates live access token, binding,
        registration, agent publication, room eligibility and returns events."""
        now = _now() if now is None else float(now)
        reg_uuid = _uuid(registration_id, "registration_id")
        limit = max(1, min(int(limit), 200))
        with self._sessions() as session:
            auth = self._auth_from_access_token(session, access_token, now)
            if auth.registration_id != str(reg_uuid):
                raise RuntimeProtocolError("scope_denied", "Registration does not match the access token", 403)
            events = session.scalars(
                select(RuntimeStreamEvent)
                .where(
                    RuntimeStreamEvent.registration_id == reg_uuid,
                    RuntimeStreamEvent.id > int(after_id),
                )
                .order_by(RuntimeStreamEvent.id.asc())
                .limit(limit)
            ).all()
            return [
                {
                    "id": int(event.id),
                    "event": event.event_type,
                    "resource_type": event.resource_type,
                    "resource_id": event.resource_id,
                    "payload_ids": dict(event.payload_ids or {}),
                    "created_at": event.created_at,
                }
                for event in events
            ]
