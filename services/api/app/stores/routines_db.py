"""Project-scoped routines and durable run history.

A routine is a recurring project task owned by a project agent. It dispatches
into an existing project room through the ordinary agent queue; it is not a
chat `ScheduleStore` entry and it never creates a room, attachment, or runtime.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from datetime import UTC, datetime
from typing import Any, Iterable

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    and_,
    cast,
    delete,
    exists,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.routine_schedule import compute_next_run, latest_due_slot
from app.stores.agent_definitions_db import AgentDefinition
from app.stores.agent_queue import AgentRuntimeQueueItem
from app.stores.base import Base
from app.stores.identity_db import ChatMessage, ChatSession, Project


ROUTINE_STATUSES = ("active", "paused", "cancelled")
RUN_STATUSES = ("queued", "running", "waiting", "completed", "failed", "cancelled")
_UNFINISHED_RUN_STATUSES = ("queued", "running", "waiting")
RUN_TRIGGERS = ("schedule", "manual")
DEFAULT_ROUTINE_STATUSES = ("active", "paused")
STAGE_STATUSES = (
    "pending",
    "ready",
    "running",
    "waiting",
    "completed",
    "failed",
    "skipped",
    "cancelled",
)
HANDOFF_STATES = ("pending", "claimed", "dispatched", "accepted", "expired", "failed")
_FLOW_NOT_FOUND = object()


class RoutineCancellationBusy(RuntimeError):
    """The cancellation transaction could not obtain its locks in time."""


def _now() -> float:
    return datetime.now(UTC).timestamp()


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _iso(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value), UTC).isoformat().replace("+00:00", "Z")


def _schedule(row: "ProjectRoutine") -> dict[str, Any]:
    return {
        "kind": row.schedule_kind,
        "interval_minutes": row.interval_minutes,
        "hour": row.hour,
        "minute": row.minute,
        "days": list(row.days or []),
        "timezone": row.timezone,
    }


def _cancel_queue_rows(session, run_ids: Iterable[uuid.UUID]) -> None:
    ids = [value for value in run_ids if value is not None]
    if not ids:
        return
    session.execute(
        update(AgentRuntimeQueueItem)
        .where(
            AgentRuntimeQueueItem.id.in_(ids),
            AgentRuntimeQueueItem.status.in_(("pending", "delivered")),
        )
        .values(status="cancelled")
    )


class ProjectRoutine(Base):
    __tablename__ = "project_routines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_routines_project",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["target_chat_session_id", "organization_id", "project_id"],
            ["chat_sessions.id", "chat_sessions.organization_id", "chat_sessions.project_id"],
            name="fk_project_routines_target_room",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            "project_id",
            name="uq_project_routines_scope_id",
        ),
        CheckConstraint(
            "status IN ('active', 'paused', 'cancelled')",
            name="ck_project_routines_status",
        ),
        CheckConstraint(
            "schedule_kind IN ('interval', 'daily')",
            name="ck_project_routines_schedule_kind",
        ),
        CheckConstraint(
            "(schedule_kind = 'interval' AND interval_minutes BETWEEN 1 AND 1440 "
            "AND hour IS NULL AND minute IS NULL) OR "
            "(schedule_kind = 'daily' AND interval_minutes IS NULL "
            "AND hour BETWEEN 0 AND 23 AND minute BETWEEN 0 AND 59)",
            name="ck_project_routines_schedule_fields",
        ),
        CheckConstraint("jsonb_typeof(days) = 'array'", name="ck_project_routines_days"),
        Index(
            "ix_project_routines_due",
            "organization_id",
            "project_id",
            "status",
            "next_run_at",
        ),
        Index(
            "ix_project_routines_target_room",
            "organization_id",
            "project_id",
            "target_chat_session_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    target_chat_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    agent_definition_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("agent_definitions.id", ondelete="SET NULL"),
        nullable=True,
    )
    agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(120), nullable=False)
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("project_agent_teams.id", ondelete="RESTRICT"),
        nullable=True,
    )
    lead_agent_definition_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("agent_definitions.id", ondelete="SET NULL"),
        nullable=True,
    )
    lead_agent_public_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    lead_agent_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    overlap_policy: Mapped[str] = mapped_column(String(16), nullable=False, default="queue")
    workspace_policy: Mapped[str] = mapped_column(String(32), nullable=False, default="per_run")
    completion_rule: Mapped[str] = mapped_column(String(32), nullable=False, default="terminal_stage")
    budget_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    flow_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    runtime_dispatch_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="legacy_room", server_default="legacy_room"
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False)
    schedule_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    interval_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hour: Mapped[int | None] = mapped_column(Integer, nullable=True)
    minute: Mapped[int | None] = mapped_column(Integer, nullable=True)
    days: Mapped[list[int]] = mapped_column(JSONB, nullable=False, default=list)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    next_run_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_run_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    last_error_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now, onupdate=_now)


class ProjectRoutineRun(Base):
    __tablename__ = "project_routine_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["routine_id", "organization_id", "project_id"],
            ["project_routines.id", "project_routines.organization_id", "project_routines.project_id"],
            name="fk_project_routine_runs_routine",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["target_chat_session_id", "organization_id", "project_id"],
            ["chat_sessions.id", "chat_sessions.organization_id", "chat_sessions.project_id"],
            name="fk_project_routine_runs_target_room",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'waiting', 'completed', 'failed', 'cancelled')",
            name="ck_project_routine_runs_status",
        ),
        CheckConstraint(
            "trigger IN ('schedule', 'manual')",
            name="ck_project_routine_runs_trigger",
        ),
        UniqueConstraint(
            "routine_id",
            "scheduled_for",
            name="uq_project_routine_runs_occurrence",
        ),
        UniqueConstraint(
            "routine_id",
            "request_key",
            name="uq_project_routine_runs_request_key",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            "project_id",
            name="uq_project_routine_runs_scope_id",
        ),
        Index("ix_project_routine_runs_routine_created", "routine_id", "created_at"),
        Index("ix_project_routine_runs_status_expires", "status", "expires_at"),
        Index(
            "ix_project_routine_runs_room_created",
            "organization_id",
            "project_id",
            "target_chat_session_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    routine_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    scheduled_for: Mapped[float | None] = mapped_column(Float, nullable=True)
    request_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    waiting_reason: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(120), nullable=False)
    target_chat_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    channel: Mapped[str] = mapped_column(String(80), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    error_code: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    dispatched_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    delivered_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    completed_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    reply_message_sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    snapshot_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    overlap_policy: Mapped[str] = mapped_column(String(16), nullable=False, default="queue")
    workspace_policy: Mapped[str] = mapped_column(String(32), nullable=False, default="per_run")
    completion_rule: Mapped[str] = mapped_column(String(32), nullable=False, default="terminal_stage")
    started_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class ProjectAgentTeam(Base):
    __tablename__ = "project_agent_teams"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_agent_teams_project",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "name",
            name="uq_project_agent_teams_project_name",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    lead_agent_definition_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("agent_definitions.id", ondelete="SET NULL"),
        nullable=True,
    )
    lead_agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    lead_agent_name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now, onupdate=_now)


class ProjectAgentTeamMember(Base):
    __tablename__ = "project_agent_team_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_agent_team_members_project",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "team_id",
            "agent_public_id",
            name="uq_project_agent_team_members_team_agent",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("project_agent_teams.id", ondelete="CASCADE"),
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    agent_definition_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("agent_definitions.id", ondelete="SET NULL"),
        nullable=True,
    )
    agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(120), nullable=False)
    role_label: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    is_lead: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class ProjectRoutinePhase(Base):
    __tablename__ = "project_routine_phases"
    __table_args__ = (
        ForeignKeyConstraint(
            ["routine_id", "organization_id", "project_id"],
            [
                "project_routines.id",
                "project_routines.organization_id",
                "project_routines.project_id",
            ],
            name="fk_project_routine_phases_routine",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "routine_id",
            "phase_key",
            name="uq_project_routine_phases_routine_key",
        ),
        UniqueConstraint(
            "routine_id",
            "position",
            name="uq_project_routine_phases_routine_position",
        ),
        UniqueConstraint(
            "id",
            "routine_id",
            "organization_id",
            "project_id",
            name="uq_project_routine_phases_scope_id",
        ),
        CheckConstraint("position >= 0", name="ck_project_routine_phases_position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    routine_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    phase_key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now, onupdate=_now)


class ProjectRoutineStage(Base):
    __tablename__ = "project_routine_stages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["routine_id", "organization_id", "project_id"],
            [
                "project_routines.id",
                "project_routines.organization_id",
                "project_routines.project_id",
            ],
            name="fk_project_routine_stages_routine",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["phase_id", "routine_id", "organization_id", "project_id"],
            [
                "project_routine_phases.id",
                "project_routine_phases.routine_id",
                "project_routine_phases.organization_id",
                "project_routine_phases.project_id",
            ],
            name="fk_project_routine_stages_phase",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "routine_id",
            "stage_key",
            name="uq_project_routine_stages_routine_key",
        ),
        UniqueConstraint(
            "phase_id",
            "position",
            name="uq_project_routine_stages_phase_position",
        ),
        CheckConstraint("position >= 0", name="ck_project_routine_stages_position"),
        CheckConstraint(
            "timeout_seconds IS NULL OR timeout_seconds BETWEEN 30 AND 86400",
            name="ck_project_routine_stages_timeout",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    routine_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    phase_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    stage_key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    agent_definition_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("agent_definitions.id", ondelete="SET NULL"),
        nullable=True,
    )
    agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(120), nullable=False)
    role_label: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    input_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    output_contract: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    required_inputs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    timeout_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    retry_policy: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: {"max_attempts": 2, "backoff_seconds": 60},
    )
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now, onupdate=_now)


class ProjectRoutineRunStage(Base):
    __tablename__ = "project_routine_run_stages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "organization_id", "project_id"],
            [
                "project_routine_runs.id",
                "project_routine_runs.organization_id",
                "project_routine_runs.project_id",
            ],
            name="fk_project_routine_run_stages_run",
            ondelete="CASCADE",
        ),
        UniqueConstraint("run_id", "stage_key", name="uq_project_routine_run_stages_run_key"),
        UniqueConstraint("delivery_id", name="uq_project_routine_run_stages_delivery_id"),
        CheckConstraint(
            "status IN ('pending', 'ready', 'running', 'waiting', 'completed', 'failed', 'skipped', 'cancelled')",
            name="ck_project_routine_run_stages_status",
        ),
        Index(
            "ix_project_routine_run_stages_dispatch",
            "status",
            "not_before",
            "created_at",
        ),
        Index(
            "ix_project_routine_run_stages_run_phase",
            "run_id",
            "phase_order",
            "stage_order",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    routine_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    phase_key: Mapped[str] = mapped_column(String(64), nullable=False)
    stage_key: Mapped[str] = mapped_column(String(64), nullable=False)
    phase_order: Mapped[int] = mapped_column(Integer, nullable=False)
    stage_order: Mapped[int] = mapped_column(Integer, nullable=False)
    phase_name: Mapped[str] = mapped_column(String(160), nullable=False)
    stage_name: Mapped[str] = mapped_column(String(160), nullable=False)
    stage_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    required_inputs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    waiting_reason: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    delivery_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    not_before: Mapped[float | None] = mapped_column(Float, nullable=True)
    dispatched_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    delivered_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    started_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    completed_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_code: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    result_artifact_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    result_message_sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    terminal_result: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now, onupdate=_now)


class ProjectRoutineArtifact(Base):
    __tablename__ = "project_routine_artifacts"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "logical_path",
            "version",
            name="uq_project_routine_artifacts_run_path_version",
        ),
        UniqueConstraint(
            "idempotency_key",
            name="uq_project_routine_artifacts_idempotency_key",
        ),
        CheckConstraint(
            "visibility IN ('run', 'phase', 'project')",
            name="ck_project_routine_artifacts_visibility",
        ),
        CheckConstraint("version >= 1", name="ck_project_routine_artifacts_version"),
        Index(
            "ix_project_routine_artifacts_run_created",
            "run_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_stage_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("project_routine_run_stages.id", ondelete="CASCADE"),
        nullable=False,
    )
    stage_key: Mapped[str] = mapped_column(String(64), nullable=False)
    logical_path: Mapped[str] = mapped_column(String(512), nullable=False)
    storage_backend: Mapped[str] = mapped_column(String(16), nullable=False, default="postgres")
    storage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    media_type: Mapped[str] = mapped_column(String(120), nullable=False, default="text/markdown")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    author_agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    input_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    schema_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="run")
    manifest: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    source_message_sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class ProjectRoutineHandoff(Base):
    __tablename__ = "project_routine_handoffs"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key",
            name="uq_project_routine_handoffs_idempotency_key",
        ),
        CheckConstraint(
            "state IN ('pending', 'claimed', 'dispatched', 'accepted', 'expired', 'failed')",
            name="ck_project_routine_handoffs_state",
        ),
        CheckConstraint(
            "kind IN ('stage_result', 'phase_ready', 'run_complete', 'human_gate')",
            name="ck_project_routine_handoffs_kind",
        ),
        Index(
            "ix_project_routine_handoffs_state_next",
            "state",
            "next_attempt_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    source_run_stage_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("project_routine_run_stages.id", ondelete="SET NULL"),
        nullable=True,
    )
    artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("project_routine_artifacts.id", ondelete="SET NULL"),
        nullable=True,
    )
    target_phase_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_stage_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    expires_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now, onupdate=_now)
    dispatched_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    accepted_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_code: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")


class ProjectRoutineRunMessage(Base):
    __tablename__ = "project_routine_run_messages"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key",
            name="uq_project_routine_run_messages_idempotency_key",
        ),
        CheckConstraint(
            "sender_kind IN ('agent', 'human', 'system')",
            name="ck_project_routine_run_messages_sender_kind",
        ),
        CheckConstraint(
            "recipient_kind IN ('run', 'phase', 'stage', 'agent')",
            name="ck_project_routine_run_messages_recipient_kind",
        ),
        CheckConstraint(
            "visibility IN ('run', 'phase', 'private')",
            name="ck_project_routine_run_messages_visibility",
        ),
        Index(
            "ix_project_routine_run_messages_run_created",
            "run_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_stage_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("project_routine_run_stages.id", ondelete="SET NULL"),
        nullable=True,
    )
    phase_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stage_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sender_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    sender_agent_public_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    sender_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    recipient_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="run")
    recipient_agent_public_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    recipient_stage_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="run")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    chat_session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    chat_message_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("chat_messages.id", ondelete="SET NULL"),
        nullable=True,
    )
    chat_sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class ProjectRoutineRunEvent(Base):
    __tablename__ = "project_routine_run_events"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_project_routine_run_events_run_seq"),
        Index("ix_project_routine_run_events_run_seq", "run_id", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="system")
    actor_id: Mapped[str] = mapped_column(String(160), nullable=False, default="system")
    stage_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    event_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class SqlAlchemyRoutineStore:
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
        self._lock = threading.Lock()

    def _sessions_for(self):
        return self._sessions()

    def list_for_project(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        statuses: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        status_list = tuple(statuses or DEFAULT_ROUTINE_STATUSES)
        invalid = set(status_list) - set(ROUTINE_STATUSES)
        if invalid:
            raise ValueError(f"invalid routine statuses: {sorted(invalid)}")
        organization_uuid = _uuid(organization_id)
        project_uuid = _uuid(project_id)
        with self._sessions() as session:
            rows = session.execute(
                select(ProjectRoutine, ChatSession.session_hash, ChatSession.title)
                .join(
                    ChatSession,
                    (ChatSession.id == ProjectRoutine.target_chat_session_id)
                    & (ChatSession.organization_id == ProjectRoutine.organization_id)
                    & (ChatSession.project_id == ProjectRoutine.project_id),
                )
                .where(
                    ProjectRoutine.organization_id == organization_uuid,
                    ProjectRoutine.project_id == project_uuid,
                    ProjectRoutine.status.in_(status_list),
                )
                .order_by(ProjectRoutine.updated_at.desc(), ProjectRoutine.created_at.desc())
            ).all()
            return [self._routine_dict(row, session_hash, title) for row, session_hash, title in rows]

    def get(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        routine_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            row = session.execute(
                select(ProjectRoutine, ChatSession.session_hash, ChatSession.title)
                .join(
                    ChatSession,
                    (ChatSession.id == ProjectRoutine.target_chat_session_id)
                    & (ChatSession.organization_id == ProjectRoutine.organization_id)
                    & (ChatSession.project_id == ProjectRoutine.project_id),
                )
                .where(
                    ProjectRoutine.organization_id == _uuid(organization_id),
                    ProjectRoutine.project_id == _uuid(project_id),
                    ProjectRoutine.id == _uuid(routine_id),
                )
            ).one_or_none()
            if row is None:
                return None
            return self._routine_dict(*row)

    def create(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        target_chat_session_id: str | uuid.UUID,
        agent_definition: dict[str, Any],
        name: str,
        instructions: str,
        schedule: dict[str, Any],
        created_by_user_id: str | uuid.UUID | None,
        now: float | None = None,
        team_id: str | uuid.UUID | None = None,
        phases: list[dict[str, Any]] | None = None,
        overlap_policy: str = "queue",
        workspace_policy: str = "per_run",
        completion_rule: str = "terminal_stage",
        budget: dict[str, Any] | None = None,
        runtime_dispatch_mode: str = "legacy_room",
    ) -> dict[str, Any]:
        if runtime_dispatch_mode not in ("legacy_room", "cloud_inbox"):
            raise ValueError("routine.dispatch_mode_invalid")
        if runtime_dispatch_mode == "cloud_inbox":
            if phases is None:
                raise ValueError("routine.cloud_inbox_requires_flow")
            from app.routine_runtime_dispatch import cloud_dispatch_enabled

            if not cloud_dispatch_enabled():
                raise ValueError("routine.cloud_dispatch_disabled")
            with self._sessions() as gate_session:
                if not self._project_has_approved_workspace(
                    gate_session, _uuid(organization_id), _uuid(project_id)
                ):
                    raise ValueError("routine.workspace_unapproved")
        created_at = _now() if now is None else now
        with self._lock, self._sessions() as session:
            try:
                team: ProjectAgentTeam | None = None
                lead_agent = agent_definition
                normalized_phases: list[dict[str, Any]] | None = None
                if phases is not None:
                    if not team_id:
                        raise ValueError("routine.team_required")
                    try:
                        team_uuid = _uuid(team_id)
                    except (ValueError, TypeError) as exc:
                        raise ValueError("routine.team_invalid") from exc
                    team = session.scalar(
                        select(ProjectAgentTeam).where(
                            ProjectAgentTeam.organization_id == _uuid(organization_id),
                            ProjectAgentTeam.project_id == _uuid(project_id),
                            ProjectAgentTeam.id == team_uuid,
                        )
                    )
                    if team is None:
                        raise ValueError("routine.team_invalid")
                    normalized_phases, lead_agent = self._normalize_flow(
                        session,
                        organization_id=_uuid(organization_id),
                        project_id=_uuid(project_id),
                        team=team,
                        phases=phases,
                        completion_rule=completion_rule,
                    )
                row = ProjectRoutine(
                    organization_id=_uuid(organization_id),
                    project_id=_uuid(project_id),
                    target_chat_session_id=_uuid(target_chat_session_id),
                    agent_definition_id=_uuid(agent_definition["id"]),
                    agent_public_id=str(agent_definition["public_id"]),
                    agent_name=str(agent_definition["name"]),
                    team_id=team.id if team is not None else None,
                    lead_agent_definition_id=_uuid(lead_agent["id"]),
                    lead_agent_public_id=str(lead_agent["public_id"]),
                    lead_agent_name=str(lead_agent["name"]),
                    overlap_policy=overlap_policy,
                    workspace_policy=workspace_policy,
                    completion_rule=completion_rule,
                    budget_json=dict(budget or {}),
                    flow_version=2 if normalized_phases is not None else 1,
                    runtime_dispatch_mode=runtime_dispatch_mode,
                    name=str(name).strip(),
                    instructions=str(instructions).strip(),
                    schedule_kind=str(schedule["kind"]),
                    interval_minutes=schedule.get("interval_minutes"),
                    hour=schedule.get("hour"),
                    minute=schedule.get("minute"),
                    days=list(schedule.get("days") or []),
                    timezone=str(schedule["timezone"]),
                    status="active",
                    next_run_at=compute_next_run(schedule, datetime.fromtimestamp(created_at, UTC)),
                    created_by_user_id=_uuid(created_by_user_id) if created_by_user_id else None,
                    created_at=created_at,
                    updated_at=created_at,
                )
                session.add(row)
                session.flush()
                if normalized_phases is not None:
                    self._insert_flow_definitions(session, row, normalized_phases, created_at)
                else:
                    self._insert_default_flow(session, row, agent_definition, created_at)
                session.commit()
            except ValueError:
                session.rollback()
                raise
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("routine could not be created") from exc
            return self._routine_dict(row, self._room_hash(session, row), self._room_title(session, row))

    def update(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        routine_id: str | uuid.UUID,
        fields: dict[str, Any],
        now: float | None = None,
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            row = session.scalar(
                select(ProjectRoutine)
                .where(
                    ProjectRoutine.organization_id == _uuid(organization_id),
                    ProjectRoutine.project_id == _uuid(project_id),
                    ProjectRoutine.id == _uuid(routine_id),
                )
                .with_for_update()
            )
            if row is None:
                return None
            if row.status == "cancelled":
                raise ValueError("routine.cancelled")
            if "name" in fields:
                row.name = str(fields["name"]).strip()
            if "instructions" in fields:
                row.instructions = str(fields["instructions"]).strip()
            if "target_chat_session_id" in fields:
                row.target_chat_session_id = _uuid(fields["target_chat_session_id"])
            if "agent_definition" in fields:
                agent = fields["agent_definition"]
                row.agent_definition_id = _uuid(agent["id"])
                row.agent_public_id = str(agent["public_id"])
                row.agent_name = str(agent["name"])
            if "schedule" in fields:
                schedule = fields["schedule"]
                row.schedule_kind = str(schedule["kind"])
                row.interval_minutes = schedule.get("interval_minutes")
                row.hour = schedule.get("hour")
                row.minute = schedule.get("minute")
                row.days = list(schedule.get("days") or [])
                row.timezone = str(schedule["timezone"])
                row.next_run_at = compute_next_run(
                    schedule,
                    datetime.fromtimestamp(_now() if now is None else now, UTC),
                )
            if "runtime_dispatch_mode" in fields:
                mode = str(fields["runtime_dispatch_mode"])
                if mode not in ("legacy_room", "cloud_inbox"):
                    raise ValueError("routine.dispatch_mode_invalid")
                if mode == "cloud_inbox":
                    if "phases" not in fields and int(row.flow_version or 1) < 2:
                        raise ValueError("routine.cloud_inbox_requires_flow")
                    from app.routine_runtime_dispatch import cloud_dispatch_enabled

                    if not cloud_dispatch_enabled():
                        raise ValueError("routine.cloud_dispatch_disabled")
                    if not self._project_has_approved_workspace(session, row.organization_id, row.project_id):
                        raise ValueError("routine.workspace_unapproved")
                row.runtime_dispatch_mode = mode
            if "phases" in fields and fields["phases"] is not None:
                team_value = fields.get("team_id") if "team_id" in fields else row.team_id
                if not team_value:
                    raise ValueError("routine.team_required")
                try:
                    team_uuid = _uuid(team_value)
                except (ValueError, TypeError) as exc:
                    raise ValueError("routine.team_invalid") from exc
                team = session.scalar(
                    select(ProjectAgentTeam).where(
                        ProjectAgentTeam.organization_id == row.organization_id,
                        ProjectAgentTeam.project_id == row.project_id,
                        ProjectAgentTeam.id == team_uuid,
                    )
                )
                if team is None:
                    raise ValueError("routine.team_invalid")
                completion_rule = str(fields.get("completion_rule") or row.completion_rule)
                normalized_phases, lead_agent = self._normalize_flow(
                    session,
                    organization_id=row.organization_id,
                    project_id=row.project_id,
                    team=team,
                    phases=fields["phases"],
                    completion_rule=completion_rule,
                )
                session.execute(delete(ProjectRoutineStage).where(ProjectRoutineStage.routine_id == row.id))
                session.execute(delete(ProjectRoutinePhase).where(ProjectRoutinePhase.routine_id == row.id))
                session.flush()
                row.team_id = team.id
                row.lead_agent_definition_id = _uuid(lead_agent["id"])
                row.lead_agent_public_id = str(lead_agent["public_id"])
                row.lead_agent_name = str(lead_agent["name"])
                row.flow_version = 2
                row.completion_rule = completion_rule
                if "overlap_policy" in fields:
                    row.overlap_policy = str(fields["overlap_policy"])
                timestamp = _now() if now is None else now
                self._insert_flow_definitions(session, row, normalized_phases, timestamp)
            if "status" in fields:
                status = str(fields["status"])
                if status not in ("active", "paused"):
                    raise ValueError("invalid routine status")
                row.status = status
                if status == "active":
                    row.next_run_at = compute_next_run(
                        _schedule(row),
                        datetime.fromtimestamp(_now() if now is None else now, UTC),
                    )
            row.updated_at = _now() if now is None else now
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("routine could not be updated") from exc
            return self._routine_dict(row, self._room_hash(session, row), self._room_title(session, row))

    def cancel(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        routine_id: str | uuid.UUID,
        cancelled_by_user_id: str | uuid.UUID | None = None,
        now: float | None = None,
    ) -> bool:
        timestamp = _now() if now is None else now
        remaining_attempts = 3
        while True:
            try:
                with self._lock, self._sessions.begin() as session:
                    # Some delivery writers acquire stage or attempt locks first.
                    # Retry the whole transaction after a lock conflict.
                    session.execute(text("SET LOCAL lock_timeout = '750ms'"))
                    row = session.scalar(
                        select(ProjectRoutine)
                        .where(
                            ProjectRoutine.organization_id == _uuid(organization_id),
                            ProjectRoutine.project_id == _uuid(project_id),
                            ProjectRoutine.id == _uuid(routine_id),
                        )
                        .with_for_update()
                    )
                    if row is None:
                        return False
                    if row.status != "cancelled":
                        row.status = "cancelled"
                        row.next_run_at = None
                        row.updated_at = timestamp
                    self._cancel_unfinished_runs(
                        session, row, cancelled_by_user_id=cancelled_by_user_id, now=timestamp,
                    )
                    return True
            except OperationalError as exc:
                if getattr(exc.orig, "pgcode", None) not in ("55P03", "40P01"):
                    raise
                remaining_attempts -= 1
                if remaining_attempts == 0:
                    raise RoutineCancellationBusy from exc

    def _cancel_unfinished_runs(
        self,
        session,
        routine: ProjectRoutine,
        *,
        cancelled_by_user_id: str | uuid.UUID | None,
        now: float,
    ) -> None:
        from app.stores.runtime_protocol_db import ProjectRoutineStageAttempt

        runs = session.scalars(
            select(ProjectRoutineRun)
            .where(
                ProjectRoutineRun.organization_id == routine.organization_id,
                ProjectRoutineRun.project_id == routine.project_id,
                ProjectRoutineRun.routine_id == routine.id,
                ProjectRoutineRun.status.in_(_UNFINISHED_RUN_STATUSES),
            )
            .with_for_update()
        ).all()
        if not runs:
            return
        run_ids = [run.id for run in runs]
        error_code, error = "routine.cancelled", "routine was cancelled"
        session.execute(
            update(ProjectRoutineRunStage)
            .where(
                ProjectRoutineRunStage.run_id.in_(run_ids),
                ProjectRoutineRunStage.status.in_(("pending", "ready", "waiting", "running")),
            )
            .values(
                status="cancelled", error_code=error_code, error=error, waiting_reason="", updated_at=now,
            )
        )
        session.execute(
            update(ProjectRoutineHandoff)
            .where(
                ProjectRoutineHandoff.run_id.in_(run_ids),
                ProjectRoutineHandoff.state.in_(("pending", "claimed", "dispatched")),
            )
            .values(state="expired", error_code=error_code, error=error, updated_at=now)
        )
        session.execute(
            update(ProjectRoutineStageAttempt)
            .where(
                ProjectRoutineStageAttempt.run_id.in_(run_ids),
                ProjectRoutineStageAttempt.status.in_(("eligible", "leased", "running")),
            )
            .values(
                status="cancelled",
                completed_at=now,
                updated_at=now,
                lease_expires_at=None,
                required_input_deadline_at=None,
            )
        )
        delivery_ids = session.scalars(
            select(ProjectRoutineRunStage.delivery_id).where(ProjectRoutineRunStage.run_id.in_(run_ids))
        ).all()
        _cancel_queue_rows(session, [*run_ids, *delivery_ids])
        for run in runs:
            previous_status = run.status
            run.status = "cancelled"
            run.error_code = error_code
            run.error = error
            run.waiting_reason = ""
            run.updated_at = now
            self._append_run_event(
                session,
                run,
                "run.cancelled",
                payload={"previous_status": previous_status, "reason": error_code},
                actor_kind="human" if cancelled_by_user_id is not None else "system",
                actor_id=str(cancelled_by_user_id) if cancelled_by_user_id is not None else "system",
                now=now,
            )

    def claim_due(self, *, now: float, limit: int = 50) -> list[dict[str, Any]]:
        claimed: list[dict[str, Any]] = []
        now_dt = datetime.fromtimestamp(now, UTC)
        with self._lock, self._sessions() as session:
            routines = session.scalars(
                select(ProjectRoutine)
                .join(Project, Project.id == ProjectRoutine.project_id)
                .where(
                    Project.organization_id == ProjectRoutine.organization_id,
                    Project.status == "active",
                    Project.archived_at.is_(None),
                    ProjectRoutine.status == "active",
                    ProjectRoutine.next_run_at.is_not(None),
                    ProjectRoutine.next_run_at <= now,
                )
                .order_by(ProjectRoutine.next_run_at.asc(), ProjectRoutine.id.asc())
                .limit(max(1, min(limit, 200)))
                .with_for_update(skip_locked=True)
            ).all()
            for routine in routines:
                scheduled_for = latest_due_slot(
                    _schedule(routine),
                    float(routine.next_run_at),
                    now_dt,
                )
                existing = session.scalar(
                    select(ProjectRoutineRun.id).where(
                        ProjectRoutineRun.routine_id == routine.id,
                        ProjectRoutineRun.scheduled_for == scheduled_for,
                    )
                )
                if existing is not None:
                    routine.next_run_at = compute_next_run(_schedule(routine), now_dt)
                    routine.updated_at = now
                    continue
                if routine.flow_version > 1:
                    run = self._create_flow_run_in_session(
                        session,
                        routine,
                        trigger="schedule",
                        scheduled_for=scheduled_for,
                        request_key=None,
                        now=now,
                    )
                    if run is None:
                        routine.next_run_at = compute_next_run(_schedule(routine), now_dt)
                        routine.updated_at = now
                        continue
                else:
                    run = self._pending_run(
                        routine,
                        trigger="schedule",
                        scheduled_for=scheduled_for,
                        request_key=None,
                    )
                session.add(run)
                session.flush()
                routine.next_run_at = compute_next_run(_schedule(routine), now_dt)
                routine.updated_at = now
                claimed.append({"routine": self._routine_dict(routine), "run": self._run_dict(run)})
            session.commit()
        return claimed

    def recover_queued(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.execute(
                select(ProjectRoutineRun, ProjectRoutine)
                .join(ProjectRoutine, ProjectRoutine.id == ProjectRoutineRun.routine_id)
                .where(
                    ProjectRoutineRun.status == "queued",
                    ProjectRoutineRun.dispatched_at.is_(None),
                    ~exists(
                        select(ProjectRoutineRunStage.id).where(
                            ProjectRoutineRunStage.run_id == ProjectRoutineRun.id
                        )
                    ),
                )
                .order_by(ProjectRoutineRun.created_at.asc())
                .limit(max(1, min(limit, 200)))
            ).all()
            return [
                {"routine": self._routine_dict(routine), "run": self._run_dict(run)}
                for run, routine in rows
            ]

    def create_manual_run(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        routine_id: str | uuid.UUID,
        request_key: str,
        trigger: str = "manual",
    ) -> dict[str, Any] | None:
        if trigger not in RUN_TRIGGERS:
            raise ValueError("invalid run trigger")
        key = str(request_key or "").strip()
        if not key:
            raise ValueError("request_key is required")
        with self._lock, self._sessions() as session:
            routine = session.scalar(
                select(ProjectRoutine)
                .join(Project, Project.id == ProjectRoutine.project_id)
                .where(
                    Project.organization_id == ProjectRoutine.organization_id,
                    Project.status == "active",
                    Project.archived_at.is_(None),
                    ProjectRoutine.organization_id == _uuid(organization_id),
                    ProjectRoutine.project_id == _uuid(project_id),
                    ProjectRoutine.id == _uuid(routine_id),
                )
                .with_for_update()
            )
            if routine is None:
                return None
            existing = session.scalar(
                select(ProjectRoutineRun).where(
                    ProjectRoutineRun.routine_id == routine.id,
                    ProjectRoutineRun.request_key == key,
                )
            )
            if existing is not None:
                return {**self._run_dict(existing), "replayed": True}
            if routine.status == "cancelled":
                return None
            if routine.flow_version > 1:
                run = self._create_flow_run_in_session(
                    session,
                    routine,
                    trigger=trigger,
                    scheduled_for=None,
                    request_key=key,
                    now=_now(),
                )
                if run is None:
                    return None
            else:
                run = self._pending_run(routine, trigger=trigger, scheduled_for=None, request_key=key)
            session.add(run)
            try:
                session.flush()
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = session.scalar(
                    select(ProjectRoutineRun).where(
                        ProjectRoutineRun.routine_id == routine.id,
                        ProjectRoutineRun.request_key == key,
                    )
                )
                if existing is None:
                    raise
                return {**self._run_dict(existing), "replayed": True}
            return {**self._run_dict(run), "replayed": False}

    def get_run(
        self,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        routine_id: str | uuid.UUID,
        run_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            row = session.execute(
                self._runs_with_room().where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.routine_id == _uuid(routine_id),
                    ProjectRoutineRun.id == _uuid(run_id),
                )
            ).one_or_none()
            return self._run_with_room_dict(*row) if row is not None else None

    def mark_run_dispatched(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        run_id: str | uuid.UUID,
        now: float,
        expires_at: float | None,
        waiting_reason: str = "",
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            run = session.scalar(
                select(ProjectRoutineRun)
                .where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.id == _uuid(run_id),
                    ProjectRoutineRun.status == "queued",
                )
                .with_for_update()
            )
            if run is None:
                return None
            run.dispatched_at = now
            run.expires_at = expires_at
            run.waiting_reason = str(waiting_reason or "")
            routine = session.get(ProjectRoutine, run.routine_id)
            if routine is not None and routine.status == "active":
                routine.last_run_at = now
                routine.updated_at = now
            session.commit()
            return self._run_dict(run)

    def mark_run_delivered(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        delivery_id: str | uuid.UUID,
        now: float,
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            stage = session.scalar(
                select(ProjectRoutineRunStage)
                .where(
                    ProjectRoutineRunStage.organization_id == _uuid(organization_id),
                    ProjectRoutineRunStage.project_id == _uuid(project_id),
                    ProjectRoutineRunStage.delivery_id == _uuid(delivery_id),
                )
                .with_for_update()
            )
            if stage is not None:
                run = session.scalar(
                    select(ProjectRoutineRun)
                    .where(
                        ProjectRoutineRun.organization_id == _uuid(organization_id),
                        ProjectRoutineRun.project_id == _uuid(project_id),
                        ProjectRoutineRun.id == stage.run_id,
                    )
                    .with_for_update()
                )
                if run is None or run.status == "cancelled":
                    return None
                if stage.delivered_at is None:
                    stage.delivered_at = now
                stage.waiting_reason = "" if stage.status == "waiting" else stage.waiting_reason
                if stage.status == "waiting" and stage.waiting_reason == "":
                    stage.status = "running"
                stage.updated_at = now
                if run.delivered_at is None:
                    run.delivered_at = now
                if run.status == "waiting":
                    run.status = "running"
                    run.waiting_reason = ""
                run.updated_at = now
                session.commit()
                return self._run_dict(run)
            run = session.scalar(
                select(ProjectRoutineRun)
                .where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.id == _uuid(delivery_id),
                    ProjectRoutineRun.status == "queued",
                )
                .with_for_update()
            )
            if run is None:
                return None
            if run.delivered_at is None:
                run.delivered_at = now
            run.waiting_reason = ""
            session.commit()
            return self._run_dict(run)

    def mark_run_completed_by_delivery(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        delivery_id: str | uuid.UUID,
        reply_sequence: int | None,
        now: float,
        target_chat_session_id: str | uuid.UUID | None = None,
        agent_public_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any] | None:
        flow_result = self._complete_flow_stage_by_delivery(
            organization_id=organization_id,
            project_id=project_id,
            delivery_id=delivery_id,
            reply_sequence=reply_sequence,
            now=now,
            target_chat_session_id=target_chat_session_id,
            agent_public_id=agent_public_id,
            agent_name=agent_name,
        )
        if flow_result is not _FLOW_NOT_FOUND:
            return flow_result
        if not isinstance(reply_sequence, int):
            return None
        with self._lock, self._sessions() as session:
            run = session.scalar(
                select(ProjectRoutineRun)
                .where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.id == _uuid(delivery_id),
                    ProjectRoutineRun.status == "queued",
                )
                .with_for_update()
            )
            if run is None:
                return None
            if (
                target_chat_session_id is not None
                and run.target_chat_session_id != _uuid(target_chat_session_id)
            ):
                return None
            if agent_public_id is not None and run.agent_public_id != str(agent_public_id):
                return None
            if agent_name is not None and run.agent_name != str(agent_name):
                return None
            persisted = session.scalar(
                select(ChatMessage.id).where(
                    ChatMessage.chat_session_id == run.target_chat_session_id,
                    ChatMessage.sequence == reply_sequence,
                )
            )
            if persisted is None:
                return None
            if run.dispatched_at is None:
                run.dispatched_at = now
            run.status = "completed"
            run.completed_at = now
            run.reply_message_sequence = reply_sequence
            run.waiting_reason = ""
            routine = session.get(ProjectRoutine, run.routine_id)
            if (
                routine is not None
                and routine.status == "active"
                and routine.last_run_at is None
            ):
                routine.last_run_at = now
                routine.updated_at = now
            session.execute(
                update(AgentRuntimeQueueItem)
                .where(
                    AgentRuntimeQueueItem.id == run.id,
                    AgentRuntimeQueueItem.status.in_(("pending", "delivered")),
                )
                .values(status="completed")
            )
            session.commit()
            return self._run_dict(run)

    def mark_run_failed(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        run_id: str | uuid.UUID,
        code: str,
        message: str,
        now: float,
        target_chat_session_id: str | uuid.UUID | None = None,
        agent_public_id: str | None = None,
        agent_name: str | None = None,
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            run = session.scalar(
                select(ProjectRoutineRun)
                .where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.id == _uuid(run_id),
                    ProjectRoutineRun.status == "queued",
                )
                .with_for_update()
            )
            if run is None:
                return None
            if (
                target_chat_session_id is not None
                and run.target_chat_session_id != _uuid(target_chat_session_id)
            ):
                return None
            if agent_public_id is not None and run.agent_public_id != str(agent_public_id):
                return None
            if agent_name is not None and run.agent_name != str(agent_name):
                return None
            run.status = "failed"
            run.error_code = str(code)[:80]
            run.error = str(message or "")
            run.waiting_reason = ""
            _cancel_queue_rows(session, [run.id])
            session.commit()
            return self._run_dict(run)

    def cancel_queued_runs(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        routine_id: str | uuid.UUID,
    ) -> int:
        with self._lock, self._sessions() as session:
            run_ids = session.scalars(
                select(ProjectRoutineRun.id).where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.routine_id == _uuid(routine_id),
                    ProjectRoutineRun.status == "queued",
                )
            ).all()
            result = session.execute(
                update(ProjectRoutineRun)
                .where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.routine_id == _uuid(routine_id),
                    ProjectRoutineRun.status == "queued",
                )
                .values(
                    status="cancelled",
                    error_code="routine.cancelled",
                    error="routine was cancelled",
                )
            )
            _cancel_queue_rows(session, run_ids)
            session.commit()
            return int(result.rowcount or 0)

    def expire_runs(
        self,
        *,
        now: float,
        runtime_wait_seconds: int,
        reply_timeout_seconds: int,
    ) -> list[dict[str, Any]]:
        expired: list[dict[str, Any]] = []
        runtime_cutoff = now - runtime_wait_seconds
        reply_cutoff = now - reply_timeout_seconds
        with self._lock, self._sessions() as session:
            runs = session.scalars(
                select(ProjectRoutineRun)
                .where(
                    ProjectRoutineRun.status == "queued",
                    or_(
                        and_(
                            ProjectRoutineRun.delivered_at.is_(None),
                            ProjectRoutineRun.created_at < runtime_cutoff,
                        ),
                        and_(
                            ProjectRoutineRun.delivered_at.is_not(None),
                            ProjectRoutineRun.delivered_at < reply_cutoff,
                        ),
                    ),
                )
                .order_by(ProjectRoutineRun.created_at.asc())
                .limit(200)
            ).all()
            expired_ids = []
            for run in runs:
                if run.delivered_at is None:
                    run.error_code = "routine.agent_runtime_unavailable"
                    run.error = "no governed runtime delivered the routine run"
                else:
                    run.error_code = "routine.agent_reply_timeout"
                    run.error = "the owner agent did not reply before the timeout"
                run.status = "failed"
                run.waiting_reason = ""
                expired_ids.append(run.id)
                expired.append(self._run_dict(run))
            _cancel_queue_rows(session, expired_ids)
            session.commit()
        return expired


    def list_runs(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        routine_id: str | uuid.UUID,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.execute(
                self._runs_with_room()
                .where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.routine_id == _uuid(routine_id),
                )
                .order_by(ProjectRoutineRun.created_at.desc())
                .limit(max(1, min(limit, 100)))
            ).all()
            return [self._run_with_room_dict(*row) for row in rows]

    @staticmethod
    def _runs_with_room():
        return select(ProjectRoutineRun, ChatSession.session_hash, ChatSession.title).join(
            ChatSession,
            and_(
                ChatSession.id == ProjectRoutineRun.target_chat_session_id,
                ChatSession.organization_id == ProjectRoutineRun.organization_id,
                ChatSession.project_id == ProjectRoutineRun.project_id,
            ),
        )

    def _run_with_room_dict(
        self, run: ProjectRoutineRun, session_hash: str, title: str | None
    ) -> dict[str, Any]:
        return {
            **self._run_dict(run),
            "target_session_hash": session_hash,
            "target_room_title": title,
        }


    def set_last_error(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        routine_id: str | uuid.UUID,
        message: str,
        now: float,
        pause: bool = False,
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            row = session.scalar(
                select(ProjectRoutine)
                .where(
                    ProjectRoutine.organization_id == _uuid(organization_id),
                    ProjectRoutine.project_id == _uuid(project_id),
                    ProjectRoutine.id == _uuid(routine_id),
                )
                .with_for_update()
            )
            if row is None:
                return None
            if row.status == "cancelled":
                return self._routine_dict(
                    row,
                    self._room_hash(session, row),
                    self._room_title(session, row),
                )
            row.last_error = str(message or "")
            row.last_error_at = now
            if pause:
                row.status = "paused"
                row.next_run_at = None
            row.updated_at = now
            session.commit()
            return self._routine_dict(row, self._room_hash(session, row), self._room_title(session, row))

    def _pending_run(
        self,
        routine: ProjectRoutine,
        *,
        trigger: str,
        scheduled_for: float | None,
        request_key: str | None,
    ) -> ProjectRoutineRun:
        return ProjectRoutineRun(
            id=uuid.uuid4(),
            organization_id=routine.organization_id,
            project_id=routine.project_id,
            routine_id=routine.id,
            scheduled_for=scheduled_for,
            request_key=request_key,
            status="queued",
            trigger=trigger,
            agent_public_id=routine.agent_public_id,
            agent_name=routine.agent_name,
            target_chat_session_id=routine.target_chat_session_id,
            channel=f"routine:{routine.id}",
            prompt=routine.instructions,
            created_at=_now(),
        )

    def _get_run(self, session, organization_id, project_id, run_id) -> ProjectRoutineRun | None:
        return session.scalar(
            select(ProjectRoutineRun).where(
                ProjectRoutineRun.organization_id == _uuid(organization_id),
                ProjectRoutineRun.project_id == _uuid(project_id),
                ProjectRoutineRun.id == _uuid(run_id),
            )
        )

    def _room_hash(self, session, routine: ProjectRoutine) -> str | None:
        return session.scalar(
            select(ChatSession.session_hash).where(
                ChatSession.id == routine.target_chat_session_id,
                ChatSession.organization_id == routine.organization_id,
                ChatSession.project_id == routine.project_id,
            )
        )

    def _room_title(self, session, routine: ProjectRoutine) -> str | None:
        return session.scalar(
            select(ChatSession.title).where(
                ChatSession.id == routine.target_chat_session_id,
                ChatSession.organization_id == routine.organization_id,
                ChatSession.project_id == routine.project_id,
            )
        )

    def _project_has_approved_workspace(self, session, organization_id: uuid.UUID, project_id: uuid.UUID) -> bool:
        from app.stores.repository_catalog_db import PlatformRepository, ProjectRepositoryBinding

        return bool(
            session.scalar(
                select(ProjectRepositoryBinding.id)
                .join(
                    PlatformRepository,
                    and_(
                        PlatformRepository.id == ProjectRepositoryBinding.repository_id,
                        PlatformRepository.organization_id == ProjectRepositoryBinding.organization_id,
                    ),
                )
                .where(
                    ProjectRepositoryBinding.organization_id == organization_id,
                    ProjectRepositoryBinding.project_id == project_id,
                    PlatformRepository.status == "ready",
                    PlatformRepository.canonical_root != "",
                    PlatformRepository.root_fingerprint != "",
                )
                .limit(1)
            )
        )

    def _legacy_dispatch_filter(self):
        """Absent marker (old run) or explicit legacy_room with integer version 1."""
        marker = ProjectRoutineRun.snapshot["runtime_dispatch"]
        version = marker["version"]
        return or_(
            ~ProjectRoutineRun.snapshot.has_key("runtime_dispatch"),
            and_(
                marker["mode"].astext == "legacy_room",
                func.jsonb_typeof(version) == "number",
                version.astext == "1",
            ),
        )

    def _routine_dict(
        self,
        row: ProjectRoutine,
        session_hash: str | None = None,
        room_title: str | None = None,
    ) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "organization_id": str(row.organization_id),
            "project_id": str(row.project_id),
            "target_chat_session_id": str(row.target_chat_session_id),
            "target_session_hash": session_hash,
            "target_room_title": room_title,
            "agent": {
                "public_id": row.agent_public_id,
                "name": row.agent_name,
                "label": row.agent_name,
            },
            "name": row.name,
            "instructions": row.instructions,
            "schedule": _schedule(row),
            "runtime_dispatch_mode": getattr(row, "runtime_dispatch_mode", "legacy_room"),
            "status": row.status,
            "next_run_at": _iso(row.next_run_at),
            "last_run_at": _iso(row.last_run_at),
            "last_error": row.last_error,
            "last_error_at": _iso(row.last_error_at),
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    def _run_dict(self, row: ProjectRoutineRun) -> dict[str, Any]:
        data = {
            "id": str(row.id),
            "organization_id": str(row.organization_id),
            "project_id": str(row.project_id),
            "routine_id": str(row.routine_id),
            "scheduled_for": _iso(row.scheduled_for),
            "request_key": row.request_key,
            "status": row.status,
            "waiting_reason": row.waiting_reason,
            "trigger": row.trigger,
            "agent_public_id": row.agent_public_id,
            "agent_name": row.agent_name,
            "target_chat_session_id": str(row.target_chat_session_id),
            "channel": row.channel,
            "prompt": row.prompt,
            "error_code": row.error_code,
            "error": row.error,
            "created_at": _iso(row.created_at),
            "dispatched_at": _iso(row.dispatched_at),
            "delivered_at": _iso(row.delivered_at),
            "completed_at": _iso(row.completed_at),
            "expires_at": _iso(row.expires_at),
            "reply_message_sequence": row.reply_message_sequence,
            "delivery_id": None if (row.snapshot or {}).get("phases") else str(row.id),
        }
        if isinstance(row.snapshot, dict) and "runtime_dispatch" in row.snapshot:
            data["runtime_dispatch"] = row.snapshot.get("runtime_dispatch")
        return data

    # --- Multi-agent flow core -------------------------------------------------

    def create_team(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        name: str,
        lead_agent_public_id: str,
        members: list[dict[str, Any]] | None = None,
        description: str = "",
        created_by_user_id: str | uuid.UUID | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        timestamp = _now() if now is None else now
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("routine.team_invalid")
        member_map: dict[str, dict[str, Any]] = {}
        for member in members or []:
            public_id = str((member or {}).get("agent_public_id") or "").strip()
            if not public_id:
                raise ValueError("routine.team_invalid")
            member_map[public_id] = dict(member)
        member_map.setdefault(str(lead_agent_public_id or "").strip(), {"agent_public_id": lead_agent_public_id})
        if not str(lead_agent_public_id or "").strip():
            raise ValueError("routine.team_invalid")
        with self._lock, self._sessions() as session:
            project = session.scalar(
                select(Project).where(
                    Project.organization_id == _uuid(organization_id),
                    Project.id == _uuid(project_id),
                    Project.status == "active",
                    Project.archived_at.is_(None),
                )
            )
            if project is None:
                raise ValueError("routine.project_unavailable")
            agents = self._published_agents(
                session,
                organization_id=_uuid(organization_id),
                project_id=_uuid(project_id),
                public_ids=list(member_map.keys()),
            )
            lead_public = str(lead_agent_public_id).strip()
            lead_agent = agents.get(lead_public)
            if lead_agent is None:
                raise ValueError("routine.team_invalid")
            team = ProjectAgentTeam(
                id=uuid.uuid4(),
                organization_id=_uuid(organization_id),
                project_id=_uuid(project_id),
                name=clean_name,
                description=str(description or "").strip(),
                lead_agent_definition_id=lead_agent.id,
                lead_agent_public_id=lead_public,
                lead_agent_name=lead_agent.name,
                created_by_user_id=_uuid(created_by_user_id) if created_by_user_id else None,
                created_at=timestamp,
                updated_at=timestamp,
            )
            session.add(team)
            session.flush()
            for public_id, member in member_map.items():
                agent = agents[public_id]
                session.add(
                    ProjectAgentTeamMember(
                        id=uuid.uuid4(),
                        team_id=team.id,
                        organization_id=_uuid(organization_id),
                        project_id=_uuid(project_id),
                        agent_definition_id=agent.id,
                        agent_public_id=agent.public_id,
                        agent_name=agent.name,
                        role_label=str(member.get("role_label") or "").strip(),
                        is_lead=(public_id == lead_public),
                        created_at=timestamp,
                    )
                )
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("routine.team_invalid") from exc
            return self._team_dict(session, team)

    def get_team(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        team_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            team = session.scalar(
                select(ProjectAgentTeam).where(
                    ProjectAgentTeam.organization_id == _uuid(organization_id),
                    ProjectAgentTeam.project_id == _uuid(project_id),
                    ProjectAgentTeam.id == _uuid(team_id),
                )
            )
            return self._team_dict(session, team) if team is not None else None

    def _team_dict(self, session, team: ProjectAgentTeam) -> dict[str, Any]:
        members = session.scalars(
            select(ProjectAgentTeamMember)
            .where(ProjectAgentTeamMember.team_id == team.id)
            .order_by(ProjectAgentTeamMember.is_lead.desc(), ProjectAgentTeamMember.created_at.asc())
        ).all()
        return {
            "id": str(team.id),
            "organization_id": str(team.organization_id),
            "project_id": str(team.project_id),
            "name": team.name,
            "description": team.description,
            "lead_agent_public_id": team.lead_agent_public_id,
            "lead_agent_name": team.lead_agent_name,
            "members": [
                {
                    "agent_public_id": member.agent_public_id,
                    "agent_name": member.agent_name,
                    "role_label": member.role_label,
                    "is_lead": member.is_lead,
                }
                for member in members
            ],
            "created_at": _iso(team.created_at),
            "updated_at": _iso(team.updated_at),
        }

    def _published_agents(
        self,
        session,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        public_ids: list[str],
    ) -> dict[str, AgentDefinition]:
        if not public_ids:
            return {}
        rows = session.scalars(
            select(AgentDefinition).where(
                AgentDefinition.organization_id == organization_id,
                AgentDefinition.project_id == project_id,
                AgentDefinition.public_id.in_(list(dict.fromkeys(public_ids))),
                AgentDefinition.lifecycle_state == "published",
            )
        ).all()
        return {row.public_id: row for row in rows}

    def _normalize_flow(
        self,
        session,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        team: ProjectAgentTeam,
        phases: list[dict[str, Any]],
        completion_rule: str,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        key_pattern = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
        if not isinstance(phases, list) or not phases:
            raise ValueError("routine.flow_invalid")
        members = session.scalars(
            select(ProjectAgentTeamMember).where(ProjectAgentTeamMember.team_id == team.id)
        ).all()
        member_ids = {member.agent_public_id for member in members}
        lead_public = team.lead_agent_public_id
        if lead_public not in member_ids:
            raise ValueError("routine.flow_invalid")
        stage_public_ids: list[str] = [lead_public]
        for raw_phase in phases:
            if not isinstance(raw_phase, dict):
                raise ValueError("routine.flow_invalid")
            for raw_stage in raw_phase.get("stages") or []:
                if not isinstance(raw_stage, dict):
                    raise ValueError("routine.flow_invalid")
                public_id = str(raw_stage.get("agent_public_id") or "").strip()
                if not public_id or public_id not in member_ids:
                    raise ValueError("routine.flow_invalid")
                stage_public_ids.append(public_id)
        agents = self._published_agents(
            session,
            organization_id=organization_id,
            project_id=project_id,
            public_ids=stage_public_ids,
        )
        lead_agent = agents.get(lead_public)
        if lead_agent is None:
            raise ValueError("routine.flow_invalid")
        normalized: list[dict[str, Any]] = []
        seen_phase_keys: set[str] = set()
        seen_stage_keys: set[str] = set()
        for phase_index, raw_phase in enumerate(phases):
            phase_key = str(raw_phase.get("phase_key") or f"phase-{phase_index + 1}").strip()
            if not key_pattern.fullmatch(phase_key) or phase_key in seen_phase_keys:
                raise ValueError("routine.flow_invalid")
            seen_phase_keys.add(phase_key)
            raw_stages = raw_phase.get("stages")
            if not isinstance(raw_stages, list) or not raw_stages:
                raise ValueError("routine.flow_invalid")
            phase_agents: set[str] = set()
            stages: list[dict[str, Any]] = []
            for stage_index, raw_stage in enumerate(raw_stages):
                stage_key = str(raw_stage.get("stage_key") or f"{phase_key}-stage-{stage_index + 1}").strip()
                if not key_pattern.fullmatch(stage_key) or stage_key in seen_stage_keys:
                    raise ValueError("routine.flow_invalid")
                seen_stage_keys.add(stage_key)
                public_id = str(raw_stage.get("agent_public_id") or "").strip()
                if public_id in phase_agents:
                    raise ValueError("routine.flow_invalid")
                phase_agents.add(public_id)
                agent = agents.get(public_id)
                if agent is None:
                    raise ValueError("routine.flow_invalid")
                contract = dict(raw_stage.get("output_contract") or {})
                logical_path = str(contract.get("logical_path") or f"{stage_key}.md").strip()
                if (
                    not logical_path
                    or logical_path.startswith("/")
                    or "\\" in logical_path
                    or any(part in {"", ".", ".."} for part in logical_path.split("/"))
                ):
                    raise ValueError("routine.flow_invalid")
                media_type = str(contract.get("media_type") or "text/markdown").strip()
                if media_type not in {"text/markdown", "text/plain", "application/json"}:
                    raise ValueError("routine.flow_invalid")
                schema = contract.get("schema") or {}
                if not isinstance(schema, dict):
                    raise ValueError("routine.flow_invalid")
                timeout = raw_stage.get("timeout_seconds")
                if timeout is not None:
                    if type(timeout) is not int or not (30 <= timeout <= 86400):
                        raise ValueError("routine.flow_invalid")
                retry = dict(raw_stage.get("retry_policy") or {})
                max_attempts = retry.get("max_attempts", 2)
                backoff = retry.get("backoff_seconds", 60)
                if type(max_attempts) is not int or not (1 <= max_attempts <= 5):
                    raise ValueError("routine.flow_invalid")
                if type(backoff) is not int or not (0 <= backoff <= 3600):
                    raise ValueError("routine.flow_invalid")
                input_refs = raw_stage.get("input_refs") or []
                if not isinstance(input_refs, list):
                    raise ValueError("routine.flow_invalid")
                from app.routine_runtime_dispatch import normalize_required_inputs

                try:
                    required_inputs = normalize_required_inputs(raw_stage.get("required_inputs"))
                except ValueError as exc:
                    raise ValueError("routine.flow_invalid") from exc
                stages.append(
                    {
                        "required_inputs": required_inputs,
                        "stage_key": stage_key,
                        "name": str(raw_stage.get("name") or stage_key).strip()[:160],
                        "stage_order": stage_index,
                        "agent_definition_id": agent.id,
                        "agent_public_id": agent.public_id,
                        "agent_name": agent.name,
                        "role_label": str(raw_stage.get("role_label") or "").strip()[:80],
                        "instructions": str(raw_stage.get("instructions") or "").strip(),
                        "input_refs": list(input_refs),
                        "output_contract": {
                            "logical_path": logical_path,
                            "media_type": media_type,
                            "schema": dict(schema),
                        },
                        "required": bool(raw_stage.get("required", True)),
                        "timeout_seconds": timeout,
                        "retry_policy": {
                            "max_attempts": max_attempts,
                            "backoff_seconds": backoff,
                        },
                    }
                )
            normalized.append(
                {
                    "phase_key": phase_key,
                    "name": str(raw_phase.get("name") or phase_key).strip()[:160],
                    "phase_order": phase_index,
                    "stages": stages,
                }
            )
        if completion_rule == "lead_signoff":
            final_stages = normalized[-1]["stages"]
            if not any(
                stage["required"] and stage["agent_public_id"] == lead_public
                for stage in final_stages
            ):
                raise ValueError("routine.flow_invalid")
        return normalized, {
            "id": str(lead_agent.id),
            "public_id": lead_agent.public_id,
            "name": lead_agent.name,
            "label": lead_agent.label,
        }

    def _insert_flow_definitions(
        self,
        session,
        routine: ProjectRoutine,
        phases: list[dict[str, Any]],
        timestamp: float,
    ) -> None:
        for phase in phases:
            phase_row = ProjectRoutinePhase(
                id=uuid.uuid4(),
                organization_id=routine.organization_id,
                project_id=routine.project_id,
                routine_id=routine.id,
                phase_key=phase["phase_key"],
                name=phase["name"],
                position=phase["phase_order"],
                created_at=timestamp,
                updated_at=timestamp,
            )
            session.add(phase_row)
            session.flush()
            for stage in phase["stages"]:
                session.add(
                    ProjectRoutineStage(
                        id=uuid.uuid4(),
                        organization_id=routine.organization_id,
                        project_id=routine.project_id,
                        routine_id=routine.id,
                        phase_id=phase_row.id,
                        stage_key=stage["stage_key"],
                        name=stage["name"],
                        position=stage["stage_order"],
                        agent_definition_id=stage["agent_definition_id"],
                        agent_public_id=stage["agent_public_id"],
                        agent_name=stage["agent_name"],
                        role_label=stage["role_label"],
                        instructions=stage["instructions"],
                        input_refs=stage["input_refs"],
                        output_contract=stage["output_contract"],
                        required=stage["required"],
                        required_inputs=stage["required_inputs"],
                        timeout_seconds=stage["timeout_seconds"],
                        retry_policy=stage["retry_policy"],
                        created_at=timestamp,
                        updated_at=timestamp,
                    )
                )

    def _insert_default_flow(
        self,
        session,
        routine: ProjectRoutine,
        agent_definition: dict[str, Any],
        timestamp: float,
    ) -> None:
        phase = ProjectRoutinePhase(
            id=uuid.uuid4(),
            organization_id=routine.organization_id,
            project_id=routine.project_id,
            routine_id=routine.id,
            phase_key="main",
            name="Main",
            position=0,
            created_at=timestamp,
            updated_at=timestamp,
        )
        session.add(phase)
        session.flush()
        session.add(
            ProjectRoutineStage(
                id=uuid.uuid4(),
                organization_id=routine.organization_id,
                project_id=routine.project_id,
                routine_id=routine.id,
                phase_id=phase.id,
                stage_key="main",
                name=str(agent_definition["name"])[:160],
                position=0,
                agent_definition_id=_uuid(agent_definition["id"]),
                agent_public_id=str(agent_definition["public_id"]),
                agent_name=str(agent_definition["name"]),
                role_label="",
                instructions=routine.instructions,
                input_refs=[],
                output_contract={
                    "logical_path": "result.md",
                    "media_type": "text/markdown",
                    "schema": {},
                },
                required=True,
                required_inputs=[],
                timeout_seconds=None,
                retry_policy={"max_attempts": 2, "backoff_seconds": 60},
                created_at=timestamp,
                updated_at=timestamp,
            )
        )

    def _create_flow_run_in_session(
        self,
        session,
        routine: ProjectRoutine,
        *,
        trigger: str,
        scheduled_for: float | None,
        request_key: str | None,
        now: float,
    ) -> ProjectRoutineRun | None:
        phases = session.scalars(
            select(ProjectRoutinePhase)
            .where(ProjectRoutinePhase.routine_id == routine.id)
            .order_by(ProjectRoutinePhase.position.asc())
        ).all()
        stages = session.scalars(
            select(ProjectRoutineStage)
            .where(ProjectRoutineStage.routine_id == routine.id)
            .order_by(ProjectRoutineStage.position.asc())
        ).all()
        if not phases or not stages:
            raise ValueError("routine.flow_invalid")
        team = (
            session.get(ProjectAgentTeam, routine.team_id)
            if routine.team_id is not None
            else None
        )
        active_run = session.scalar(
            select(ProjectRoutineRun.id).where(
                ProjectRoutineRun.routine_id == routine.id,
                ProjectRoutineRun.status.in_(("queued", "running", "waiting")),
            )
        )
        overlap = str(routine.overlap_policy or "queue")
        if overlap == "skip" and active_run is not None:
            return None
        should_start = active_run is None or overlap == "allow"
        phase_by_id = {phase.id: phase for phase in phases}
        snapshot = {
            "routine": {
                "id": str(routine.id),
                "name": routine.name,
                "instructions": routine.instructions,
                "schedule": _schedule(routine),
                "target_chat_session_id": str(routine.target_chat_session_id),
                "overlap_policy": overlap,
                "workspace_policy": routine.workspace_policy,
                "completion_rule": routine.completion_rule,
                "budget": dict(routine.budget_json or {}),
                "flow_version": routine.flow_version,
                "runtime_dispatch_mode": routine.runtime_dispatch_mode,
            },
            "runtime_dispatch": {"mode": routine.runtime_dispatch_mode, "version": 1},
            "team": self._team_dict(session, team) if team is not None else None,
            "phases": [
                {
                    "phase_key": phase.phase_key,
                    "name": phase.name,
                    "position": phase.position,
                    "stages": [
                        {
                            "stage_key": stage.stage_key,
                            "name": stage.name,
                            "position": stage.position,
                            "agent_definition_id": str(stage.agent_definition_id) if stage.agent_definition_id else None,
                            "agent_public_id": stage.agent_public_id,
                            "agent_name": stage.agent_name,
                            "role_label": stage.role_label,
                            "instructions": stage.instructions,
                            "input_refs": list(stage.input_refs or []),
                            "output_contract": dict(stage.output_contract or {}),
                            "required": bool(stage.required),
                            "required_inputs": list(stage.required_inputs or []),
                            "timeout_seconds": stage.timeout_seconds,
                            "retry_policy": dict(stage.retry_policy or {}),
                        }
                        for stage in stages
                        if stage.phase_id == phase.id
                    ],
                }
                for phase in phases
            ],
        }
        run = ProjectRoutineRun(
            id=uuid.uuid4(),
            organization_id=routine.organization_id,
            project_id=routine.project_id,
            routine_id=routine.id,
            scheduled_for=scheduled_for,
            request_key=request_key,
            status="queued",
            trigger=trigger,
            agent_public_id=routine.lead_agent_public_id or routine.agent_public_id,
            agent_name=routine.lead_agent_name or routine.agent_name,
            target_chat_session_id=routine.target_chat_session_id,
            channel=f"routine:{routine.id}",
            prompt=routine.instructions,
            created_at=now,
            snapshot=snapshot,
            snapshot_version=1,
            overlap_policy=overlap,
            workspace_policy=routine.workspace_policy,
            completion_rule=routine.completion_rule,
            started_at=None,
            updated_at=now,
        )
        session.add(run)
        session.flush()
        for stage in stages:
            phase = phase_by_id[stage.phase_id]
            stage_snapshot = {
                "phase_key": phase.phase_key,
                "phase_name": phase.name,
                "phase_order": phase.position,
                "stage_key": stage.stage_key,
                "stage_name": stage.name,
                "stage_order": stage.position,
                "agent_definition_id": str(stage.agent_definition_id) if stage.agent_definition_id else None,
                "agent_public_id": stage.agent_public_id,
                "agent_name": stage.agent_name,
                "role_label": stage.role_label,
                "instructions": stage.instructions,
                "input_refs": list(stage.input_refs or []),
                "output_contract": dict(stage.output_contract or {}),
                "required": bool(stage.required),
                "required_inputs": list(stage.required_inputs or []),
                "timeout_seconds": stage.timeout_seconds,
                "retry_policy": dict(stage.retry_policy or {}),
            }
            first_phase = phase.position == phases[0].position
            session.add(
                ProjectRoutineRunStage(
                    id=uuid.uuid4(),
                    organization_id=routine.organization_id,
                    project_id=routine.project_id,
                    run_id=run.id,
                    routine_id=routine.id,
                    phase_key=phase.phase_key,
                    stage_key=stage.stage_key,
                    phase_order=phase.position,
                    stage_order=stage.position,
                    phase_name=phase.name,
                    stage_name=stage.name,
                    stage_snapshot=stage_snapshot,
                    required_inputs=list(stage.required_inputs or []),
                    status="ready" if should_start and first_phase else "pending",
                    waiting_reason="",
                    attempt=0,
                    created_at=now,
                    updated_at=now,
                )
            )
        self._append_run_event(
            session,
            run,
            "run.created",
            payload={
                "routine_id": str(routine.id),
                "trigger": trigger,
                "request_key": request_key,
                "overlap_policy": overlap,
                "started": should_start,
            },
            now=now,
        )
        if should_start:
            first_phase = phases[0]
            session.add(
                ProjectRoutineHandoff(
                    id=uuid.uuid4(),
                    organization_id=routine.organization_id,
                    project_id=routine.project_id,
                    run_id=run.id,
                    target_phase_key=first_phase.phase_key,
                    kind="phase_ready",
                    state="pending",
                    idempotency_key=f"phase_ready:{run.id}:{first_phase.phase_key}",
                    attempts=0,
                    next_attempt_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
        return run

    def run_has_stages(self, run_id: str | uuid.UUID) -> bool:
        with self._sessions() as session:
            return bool(
                session.scalar(
                    select(ProjectRoutineRunStage.id)
                    .where(ProjectRoutineRunStage.run_id == _uuid(run_id))
                    .limit(1)
                )
            )

    def list_input_artifacts(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        run_id: str | uuid.UUID,
        before_phase_order: int,
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.execute(
                select(ProjectRoutineArtifact, ProjectRoutineRunStage)
                .join(ProjectRoutineRunStage, ProjectRoutineRunStage.id == ProjectRoutineArtifact.run_stage_id)
                .where(
                    ProjectRoutineArtifact.organization_id == _uuid(organization_id),
                    ProjectRoutineArtifact.project_id == _uuid(project_id),
                    ProjectRoutineArtifact.run_id == _uuid(run_id),
                    ProjectRoutineRunStage.phase_order < int(before_phase_order),
                    ProjectRoutineArtifact.visibility.in_(("run", "project", "phase")),
                )
                .order_by(
                    ProjectRoutineRunStage.phase_order.asc(),
                    ProjectRoutineRunStage.stage_order.asc(),
                    ProjectRoutineArtifact.created_at.asc(),
                    ProjectRoutineArtifact.version.desc(),
                )
            ).all()
            return [
                {
                    "id": str(artifact.id),
                    "stage_key": artifact.stage_key,
                    "logical_path": artifact.logical_path,
                    "media_type": artifact.media_type,
                    "version": artifact.version,
                    "sha256": artifact.sha256,
                    "content": artifact.content,
                    "visibility": artifact.visibility,
                    "phase_order": stage.phase_order,
                }
                for artifact, stage in rows
            ]

    def claim_ready_flow_stages(
        self,
        *,
        now: float,
        limit: int = 100,
        run_id: str | uuid.UUID | None = None,
        organization_id: str | uuid.UUID | None = None,
        project_id: str | uuid.UUID | None = None,
    ) -> list[dict[str, Any]]:
        if run_id is not None and (organization_id is None or project_id is None):
            raise ValueError("scoped stage claim requires organization_id and project_id")
        claimed: list[dict[str, Any]] = []
        with self._lock, self._sessions() as session:
            query = (
                select(ProjectRoutineRunStage, ProjectRoutineRun, ProjectRoutine)
                .join(ProjectRoutineRun, ProjectRoutineRun.id == ProjectRoutineRunStage.run_id)
                .join(ProjectRoutine, ProjectRoutine.id == ProjectRoutineRun.routine_id)
                .join(Project, Project.id == ProjectRoutine.project_id)
                .where(
                    Project.organization_id == ProjectRoutine.organization_id,
                    Project.status == "active",
                    Project.archived_at.is_(None),
                    ProjectRoutine.status == "active",
                    ProjectRoutineRun.status.in_(("queued", "running", "waiting")),
                    self._legacy_dispatch_filter(),
                    or_(
                        and_(
                            ProjectRoutineRunStage.status == "ready",
                            or_(
                                ProjectRoutineRunStage.not_before.is_(None),
                                ProjectRoutineRunStage.not_before <= now,
                            ),
                        ),
                        and_(
                            ProjectRoutineRunStage.status == "waiting",
                            ProjectRoutineRunStage.waiting_reason == "dispatching",
                        ),
                    ),
                )
            )
            if organization_id is not None:
                organization_uuid = _uuid(organization_id)
                query = query.where(
                    ProjectRoutineRunStage.organization_id == organization_uuid,
                    ProjectRoutineRun.organization_id == organization_uuid,
                    ProjectRoutine.organization_id == organization_uuid,
                    Project.organization_id == organization_uuid,
                )
            if project_id is not None:
                project_uuid = _uuid(project_id)
                query = query.where(
                    ProjectRoutineRunStage.project_id == project_uuid,
                    ProjectRoutineRun.project_id == project_uuid,
                    ProjectRoutine.project_id == project_uuid,
                    Project.id == project_uuid,
                )
            if run_id is not None:
                run_uuid = _uuid(run_id)
                query = query.where(ProjectRoutineRun.id == run_uuid)
            rows = session.execute(
                query.order_by(
                    ProjectRoutineRunStage.created_at.asc(),
                    ProjectRoutineRunStage.phase_order.asc(),
                    ProjectRoutineRunStage.stage_order.asc(),
                )
                .limit(max(1, min(limit, 200)))
                .with_for_update(skip_locked=True)
            ).all()
            for stage, run, routine in rows:
                was_ready = stage.status == "ready"
                if was_ready:
                    if stage.delivery_id is None:
                        stage.attempt = 1 if stage.attempt <= 0 else stage.attempt + 1
                        stage.delivery_id = uuid.uuid4()
                    stage.status = "waiting"
                    stage.waiting_reason = "dispatching"
                    stage.updated_at = now
                    if run.status == "queued":
                        run.status = "running"
                        run.started_at = run.started_at or now
                        run.dispatched_at = run.dispatched_at or now
                        run.updated_at = now
                    self._append_run_event(
                        session,
                        run,
                        "stage.claimed",
                        actor_kind="system",
                        actor_id="routine_runner",
                        stage_key=stage.stage_key,
                        payload={
                            "attempt": stage.attempt,
                            "delivery_id": str(stage.delivery_id),
                            "phase_key": stage.phase_key,
                        },
                        now=now,
                    )
                else:
                    stage.updated_at = now
                claimed.append(
                    {
                        "routine": self._routine_dict(
                            routine,
                            self._room_hash(session, routine),
                            self._room_title(session, routine),
                        ),
                        "run": self._run_dict(run),
                        "stage": _stage_dict(stage),
                    }
                )
            session.commit()
        return claimed

    def mark_stage_dispatched(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        run_id: str | uuid.UUID,
        stage_id: str | uuid.UUID,
        delivery_id: str | uuid.UUID,
        now: float,
        expires_at: float | None,
        waiting_reason: str = "",
        expires_seconds: int | None = None,
    ) -> dict[str, Any] | None:
        reason = str(waiting_reason or "")
        with self._lock, self._sessions() as session:
            stage = session.scalar(
                select(ProjectRoutineRunStage)
                .where(
                    ProjectRoutineRunStage.organization_id == _uuid(organization_id),
                    ProjectRoutineRunStage.project_id == _uuid(project_id),
                    ProjectRoutineRunStage.run_id == _uuid(run_id),
                    ProjectRoutineRunStage.id == _uuid(stage_id),
                )
                .with_for_update()
            )
            if stage is None or stage.delivery_id != _uuid(delivery_id):
                return None
            if stage.status not in ("waiting", "running"):
                return None
            run = session.scalar(
                select(ProjectRoutineRun)
                .where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.id == _uuid(run_id),
                )
                .with_for_update()
            )
            if run is None or run.status == "cancelled":
                return None
            stage.dispatched_at = stage.dispatched_at or now
            stage.started_at = stage.started_at or now
            stage.expires_at = expires_at
            stage.waiting_reason = reason
            stage.status = "running" if not reason else "waiting"
            stage.updated_at = now
            run.status = stage.status
            run.dispatched_at = run.dispatched_at or now
            run.started_at = run.started_at or now
            run.waiting_reason = reason if stage.status == "waiting" else ""
            run.updated_at = now
            routine = session.get(ProjectRoutine, run.routine_id)
            if routine is not None and routine.status == "active":
                routine.last_run_at = now
                routine.updated_at = now
            queue_row = session.get(AgentRuntimeQueueItem, stage.delivery_id)
            if queue_row is not None:
                payload = dict(queue_row.payload or {})
                payload["pdo_routine_stage_v1"] = {
                    "run_id": str(run.id),
                    "routine_id": str(run.routine_id),
                    "phase_key": stage.phase_key,
                    "stage_key": stage.stage_key,
                    "stage_id": str(stage.id),
                    "attempt": stage.attempt,
                    "agent_public_id": str((stage.stage_snapshot or {}).get("agent_public_id") or ""),
                    "visibility": "run",
                }
                queue_row.payload = payload
            handoffs = session.scalars(
                select(ProjectRoutineHandoff)
                .where(
                    ProjectRoutineHandoff.run_id == run.id,
                    ProjectRoutineHandoff.target_phase_key == stage.phase_key,
                    ProjectRoutineHandoff.state.in_(("pending", "claimed", "dispatched")),
                )
                .with_for_update()
            ).all()
            for handoff in handoffs:
                handoff.state = "accepted"
                handoff.attempts = max(1, int(handoff.attempts or 0) + 1)
                handoff.dispatched_at = handoff.dispatched_at or now
                handoff.accepted_at = now
                handoff.updated_at = now
            self._append_run_event(
                session,
                run,
                "stage.dispatched",
                actor_kind="system",
                actor_id="routine_runner",
                stage_key=stage.stage_key,
                payload={
                    "attempt": stage.attempt,
                    "delivery_id": str(stage.delivery_id),
                    "waiting_reason": reason,
                },
                now=now,
            )
            session.commit()
            return self._run_dict(run)

    def apply_complete_flow_stage_in_session(
        self,
        session,
        *,
        stage: ProjectRoutineRunStage,
        run: ProjectRoutineRun,
        content: str,
        expected_agent: str,
        attempt_number: int,
        reply_sequence: int | None,
        chat_message_id: uuid.UUID | None,
        now: float,
    ) -> dict[str, Any] | None:
        """Shared transactional stage completion for legacy reply and runtime paths.

        Caller locks stage/run and validates entry-specific correlation first.
        Uses the authoritative durable attempt number for artifact, message and
        handoff identity, and never commits (caller commits the surrounding tx).
        """
        snapshot = dict(stage.stage_snapshot or {})
        content = str(content or "")
        contract = dict(snapshot.get("output_contract") or {})
        logical_path = str(contract.get("logical_path") or f"{stage.stage_key}.md")
        media_type = str(contract.get("media_type") or "text/markdown")
        schema = contract.get("schema") if isinstance(contract.get("schema"), dict) else {}
        if media_type == "application/json":
            try:
                parsed = json.loads(content)
            except ValueError:
                return None
            if schema and not isinstance(parsed, (dict, list)):
                return None
        artifact_key = f"stage_result:{run.id}:{stage.stage_key}:{attempt_number}"
        if session.scalar(
            select(ProjectRoutineArtifact.id).where(
                ProjectRoutineArtifact.idempotency_key == artifact_key
            )
        ):
            return None
        existing_version = session.scalar(
            select(func.max(ProjectRoutineArtifact.version)).where(
                ProjectRoutineArtifact.run_id == run.id,
                ProjectRoutineArtifact.logical_path == logical_path,
            )
        )
        version = int(existing_version or 0) + 1
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        artifact = ProjectRoutineArtifact(
            id=uuid.uuid4(),
            organization_id=run.organization_id,
            project_id=run.project_id,
            run_id=run.id,
            run_stage_id=stage.id,
            stage_key=stage.stage_key,
            logical_path=logical_path,
            storage_backend="postgres",
            storage_key=f"routines/{run.routine_id}/runs/{run.id}/{logical_path}@{version}",
            media_type=media_type,
            version=version,
            sha256=digest,
            byte_size=len(content.encode("utf-8")),
            content=content,
            author_agent_public_id=expected_agent,
            input_refs=list(snapshot.get("input_refs") or []),
            schema_json=dict(schema or {}),
            visibility="run",
            manifest={
                "run_id": str(run.id),
                "stage_key": stage.stage_key,
                "attempt": attempt_number,
                "sha256": digest,
            },
            source_message_sequence=reply_sequence,
            idempotency_key=artifact_key,
            created_at=now,
        )
        session.add(artifact)
        session.flush()
        stage.status = "completed"
        stage.completed_at = now
        stage.started_at = stage.started_at or now
        stage.waiting_reason = ""
        stage.error_code = ""
        stage.error = ""
        stage.result_artifact_id = artifact.id
        stage.result_message_sequence = reply_sequence
        stage.terminal_result = {
            "artifact_id": str(artifact.id),
            "logical_path": logical_path,
            "sha256": digest,
        }
        stage.updated_at = now
        queue_row = session.get(AgentRuntimeQueueItem, stage.delivery_id) if stage.delivery_id is not None else None
        if queue_row is not None:
            queue_row.status = "completed"
            queue_row.acked_at = queue_row.acked_at or now
        session.add(
            ProjectRoutineRunMessage(
                id=uuid.uuid4(),
                organization_id=run.organization_id,
                project_id=run.project_id,
                run_id=run.id,
                run_stage_id=stage.id,
                phase_key=stage.phase_key,
                stage_key=stage.stage_key,
                sender_kind="agent",
                sender_agent_public_id=expected_agent,
                sender_user_id=None,
                recipient_kind="run",
                visibility="run",
                content=content,
                chat_session_id=run.target_chat_session_id,
                chat_message_id=chat_message_id,
                chat_sequence=reply_sequence,
                idempotency_key=f"stage_result_message:{run.id}:{stage.stage_key}:{attempt_number}",
                created_at=now,
            )
        )
        next_phase_order = session.scalar(
            select(func.min(ProjectRoutineRunStage.phase_order)).where(
                ProjectRoutineRunStage.run_id == run.id,
                ProjectRoutineRunStage.phase_order > stage.phase_order,
            )
        )
        next_phase_key: str | None = None
        next_phase_stages: list[ProjectRoutineRunStage] = []
        if next_phase_order is not None:
            next_phase_stages = list(
                session.scalars(
                    select(ProjectRoutineRunStage)
                    .where(
                        ProjectRoutineRunStage.run_id == run.id,
                        ProjectRoutineRunStage.phase_order == int(next_phase_order),
                    )
                    .order_by(
                        ProjectRoutineRunStage.stage_order.asc(),
                        ProjectRoutineRunStage.id.asc(),
                    )
                ).all()
            )
            if next_phase_stages:
                next_phase_key = next_phase_stages[0].phase_key
        handoff = ProjectRoutineHandoff(
            id=uuid.uuid4(),
            organization_id=run.organization_id,
            project_id=run.project_id,
            run_id=run.id,
            source_run_stage_id=stage.id,
            artifact_id=artifact.id,
            target_phase_key=next_phase_key,
            target_stage_key=None,
            kind="stage_result",
            state="pending",
            idempotency_key=f"stage_result:{run.id}:{stage.stage_key}:{attempt_number}",
            attempts=0,
            next_attempt_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(handoff)
        session.flush()
        self._append_run_event(
            session,
            run,
            "stage.completed",
            actor_kind="agent",
            actor_id=expected_agent,
            stage_key=stage.stage_key,
            payload={
                "attempt": attempt_number,
                "artifact_id": str(artifact.id),
                "sha256": digest,
                "logical_path": logical_path,
            },
            now=now,
        )
        self._append_run_event(
            session,
            run,
            "artifact.created",
            actor_kind="agent",
            actor_id=expected_agent,
            stage_key=stage.stage_key,
            payload={
                "artifact_id": str(artifact.id),
                "logical_path": logical_path,
                "version": version,
                "sha256": digest,
                "visibility": "run",
            },
            now=now,
        )
        self._append_run_event(
            session,
            run,
            "handoff.created",
            actor_kind="system",
            actor_id="routine_store",
            stage_key=stage.stage_key,
            payload={
                "handoff_id": str(handoff.id),
                "artifact_id": str(artifact.id),
                "target_phase_key": handoff.target_phase_key,
            },
            now=now,
        )
        phase_stages = session.scalars(
            select(ProjectRoutineRunStage).where(
                ProjectRoutineRunStage.run_id == run.id,
                ProjectRoutineRunStage.phase_order == stage.phase_order,
                ProjectRoutineRunStage.phase_key == stage.phase_key,
            )
        ).all()
        required_complete = all(
            item.status == "completed"
            for item in phase_stages
            if bool((item.stage_snapshot or {}).get("required", True))
        )
        if required_complete:
            self._append_run_event(
                session,
                run,
                "phase.completed",
                actor_kind="system",
                actor_id="routine_store",
                stage_key=stage.stage_key,
                payload={"phase_key": stage.phase_key},
                now=now,
            )
            if next_phase_key is not None:
                next_stages = next_phase_stages
                for next_stage in next_stages:
                    if next_stage.status == "pending":
                        next_stage.status = "ready"
                        next_stage.updated_at = now
                phase_handoff_key = f"phase_ready:{run.id}:{next_phase_key}"
                if session.scalar(
                    select(ProjectRoutineHandoff.id).where(
                        ProjectRoutineHandoff.idempotency_key == phase_handoff_key
                    )
                ) is None:
                    session.add(
                        ProjectRoutineHandoff(
                            id=uuid.uuid4(),
                            organization_id=run.organization_id,
                            project_id=run.project_id,
                            run_id=run.id,
                            target_phase_key=next_phase_key,
                            kind="phase_ready",
                            state="pending",
                            idempotency_key=phase_handoff_key,
                            attempts=0,
                            next_attempt_at=now,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                run.status = "running"
                run.waiting_reason = ""
                run.updated_at = now
                self._append_run_event(
                    session,
                    run,
                    "phase.advanced",
                    actor_kind="system",
                    actor_id="routine_store",
                    payload={
                        "from_phase_key": stage.phase_key,
                        "to_phase_key": next_phase_key,
                    },
                    now=now,
                )
            else:
                completion_rule = str(run.completion_rule or "terminal_stage")
                if completion_rule == "human_gate":
                    run.status = "waiting"
                    run.waiting_reason = "human_gate"
                    run.updated_at = now
                    gate_key = f"human_gate:{run.id}"
                    if session.scalar(
                        select(ProjectRoutineHandoff.id).where(
                            ProjectRoutineHandoff.idempotency_key == gate_key
                        )
                    ) is None:
                        session.add(
                            ProjectRoutineHandoff(
                                id=uuid.uuid4(),
                                organization_id=run.organization_id,
                                project_id=run.project_id,
                                run_id=run.id,
                                target_phase_key=stage.phase_key,
                                kind="human_gate",
                                state="pending",
                                idempotency_key=gate_key,
                                attempts=0,
                                next_attempt_at=now,
                                created_at=now,
                                updated_at=now,
                            )
                        )
                    self._append_run_event(
                        session,
                        run,
                        "run.waiting_gate",
                        payload={"completion_rule": completion_rule},
                        now=now,
                    )
                else:
                    for other in session.scalars(
                        select(ProjectRoutineRunStage).where(
                            ProjectRoutineRunStage.run_id == run.id
                        )
                    ).all():
                        if other.status not in ("completed", "failed", "skipped", "cancelled"):
                            other.status = "cancelled"
                            other.updated_at = now
                    run.status = "completed"
                    run.completed_at = now
                    run.waiting_reason = ""
                    run.updated_at = now
                    routine = session.get(ProjectRoutine, run.routine_id)
                    if routine is not None:
                        routine.last_run_at = now
                        routine.updated_at = now
                    self._append_run_event(
                        session,
                        run,
                        "run.completed",
                        payload={
                            "completion_rule": completion_rule,
                            "final_stage_key": stage.stage_key,
                        },
                        now=now,
                    )
                    for pending_handoff in session.scalars(
                        select(ProjectRoutineHandoff).where(
                            ProjectRoutineHandoff.run_id == run.id,
                            ProjectRoutineHandoff.state.in_(("pending", "claimed", "dispatched")),
                        )
                    ).all():
                        pending_handoff.state = "accepted"
                        pending_handoff.attempts = max(1, int(pending_handoff.attempts or 0) + 1)
                        pending_handoff.dispatched_at = pending_handoff.dispatched_at or now
                        pending_handoff.accepted_at = now
                        pending_handoff.updated_at = now
                    if routine is not None:
                        self._activate_next_queued_flow_run(
                            session,
                            routine,
                            from_run_id=run.id,
                            now=now,
                        )
        else:
            run.status = (
                "running"
                if any(item.status == "running" for item in phase_stages)
                else "waiting"
            )
            run.waiting_reason = ""
            run.updated_at = now
        return {
            "run": self._run_dict(run),
            "artifact_id": str(artifact.id),
            "handoff_id": str(handoff.id),
            "terminal_result": dict(stage.terminal_result or {}),
        }

    def _complete_flow_stage_by_delivery(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        delivery_id: str | uuid.UUID,
        reply_sequence: int | None,
        now: float,
        target_chat_session_id: str | uuid.UUID | None = None,
        agent_public_id: str | None = None,
        agent_name: str | None = None,
    ) -> Any:
        try:
            delivery_uuid = _uuid(delivery_id)
        except (ValueError, TypeError):
            return _FLOW_NOT_FOUND
        with self._lock, self._sessions() as session:
            stage_probe = session.scalar(
                select(ProjectRoutineRunStage.id).where(
                    ProjectRoutineRunStage.organization_id == _uuid(organization_id),
                    ProjectRoutineRunStage.project_id == _uuid(project_id),
                    ProjectRoutineRunStage.delivery_id == delivery_uuid,
                )
            )
            if stage_probe is None:
                return _FLOW_NOT_FOUND
            if not isinstance(reply_sequence, int):
                return None
            stage = session.scalar(
                select(ProjectRoutineRunStage)
                .where(ProjectRoutineRunStage.id == stage_probe)
                .with_for_update()
            )
            if stage is None:
                return None
            run = session.scalar(
                select(ProjectRoutineRun)
                .where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.id == stage.run_id,
                    self._legacy_dispatch_filter(),
                )
                .with_for_update()
            )
            if run is None or run.status == "cancelled":
                return None
            snapshot = dict(stage.stage_snapshot or {})
            if stage.status in ("completed", "failed", "cancelled", "skipped"):
                return None
            if stage.status not in ("running", "waiting") or stage.waiting_reason == "dispatching":
                return None
            if stage.delivery_id != delivery_uuid:
                return None
            if target_chat_session_id is not None and run.target_chat_session_id != _uuid(target_chat_session_id):
                return None
            expected_agent = str(snapshot.get("agent_public_id") or "")
            if agent_public_id is not None and expected_agent != str(agent_public_id):
                return None
            if agent_name is not None and str(snapshot.get("agent_name") or "") != str(agent_name):
                return None
            message = session.scalar(
                select(ChatMessage).where(
                    ChatMessage.chat_session_id == run.target_chat_session_id,
                    ChatMessage.sequence == reply_sequence,
                )
            )
            if message is None:
                return None
            try:
                metadata = json.loads(message.metadata_json or "{}")
            except (TypeError, ValueError):
                metadata = {}
            if not isinstance(metadata, dict):
                metadata = {}
            sender, correlated_delivery_id = self._reply_correlation(metadata)
            if sender != expected_agent:
                return None
            if correlated_delivery_id != str(delivery_uuid):
                return None
            completed = self.apply_complete_flow_stage_in_session(
                session,
                stage=stage,
                run=run,
                content=str(message.content or ""),
                expected_agent=expected_agent,
                attempt_number=int(stage.attempt),
                reply_sequence=reply_sequence,
                chat_message_id=message.id,
                now=now,
            )
            if completed is None:
                return None
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                raise
            return completed["run"]

    @staticmethod
    def _reply_correlation(metadata: dict[str, Any]) -> tuple[str, str]:
        sender = str(metadata.get("sender") or "")
        nested = metadata.get("metadata")
        delivery_id = ""
        if isinstance(nested, dict):
            delivery_id = str(nested.get("routine_delivery_id") or "")
        if not delivery_id:
            delivery_id = str(metadata.get("routine_delivery_id") or "")
        return sender, delivery_id

    def _find_correlated_flow_reply(
        self,
        session,
        *,
        run: ProjectRoutineRun,
        stage: ProjectRoutineRunStage,
        snapshot: dict[str, Any],
    ) -> ChatMessage | None:
        expected_agent = str(snapshot.get("agent_public_id") or "")
        if not expected_agent or stage.delivery_id is None:
            return None
        rows = session.scalars(
            select(ChatMessage)
            .where(
                ChatMessage.chat_session_id == run.target_chat_session_id,
                ChatMessage.metadata_json.like(f"%{stage.delivery_id}%"),
            )
            .order_by(ChatMessage.sequence.asc(), ChatMessage.id.asc())
        ).all()
        for message in rows:
            try:
                metadata = json.loads(message.metadata_json or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(metadata, dict):
                continue
            sender, delivery_id = self._reply_correlation(metadata)
            if sender == expected_agent and delivery_id == str(stage.delivery_id):
                return message
        return None

    def recover_flow_replies(
        self,
        *,
        now: float,
        limit: int = 100,
        organization_id: str | uuid.UUID | None = None,
        project_id: str | uuid.UUID | None = None,
    ) -> list[dict[str, Any]]:
        """Complete durable flow attempts whose correlated room reply was persisted before commit."""
        if organization_id is not None and project_id is None:
            raise ValueError("scoped reply recovery requires project_id")
        batch_limit = max(1, min(limit, 200))
        recovered: list[dict[str, Any]] = []
        with self._sessions() as session:
            possible_reply = select(ChatMessage.id).where(
                ChatMessage.chat_session_id == ProjectRoutineRun.target_chat_session_id,
                ChatMessage.metadata_json.contains(cast(ProjectRoutineRunStage.delivery_id, String)),
            ).exists()
            query = (
                select(ProjectRoutineRunStage, ProjectRoutineRun)
                .join(ProjectRoutineRun, ProjectRoutineRun.id == ProjectRoutineRunStage.run_id)
                .where(
                    ProjectRoutineRunStage.status.in_(("running", "waiting")),
                    ProjectRoutineRunStage.delivery_id.is_not(None),
                    ProjectRoutineRunStage.waiting_reason != "dispatching",
                    ProjectRoutineRun.status.in_(("queued", "running", "waiting")),
                    self._legacy_dispatch_filter(),
                    possible_reply,
                )
            )
            if organization_id is not None:
                organization_uuid = _uuid(organization_id)
                query = query.where(
                    ProjectRoutineRunStage.organization_id == organization_uuid,
                    ProjectRoutineRun.organization_id == organization_uuid,
                )
            if project_id is not None:
                project_uuid = _uuid(project_id)
                query = query.where(
                    ProjectRoutineRunStage.project_id == project_uuid,
                    ProjectRoutineRun.project_id == project_uuid,
                )
            query = query.order_by(
                ProjectRoutineRunStage.created_at.asc(),
                ProjectRoutineRunStage.phase_order.asc(),
                ProjectRoutineRunStage.stage_order.asc(),
                ProjectRoutineRunStage.id.asc(),
            )
            # Limit successful recoveries so an unmatched or stale reply cannot
            # keep a later valid reply out of every batch.
            with session.execute(query.execution_options(yield_per=batch_limit)) as candidates:
                for stage, run in candidates:
                    snapshot = dict(stage.stage_snapshot or {})
                    message = self._find_correlated_flow_reply(session, run=run, stage=stage, snapshot=snapshot)
                    if message is None:
                        continue
                    completed = self._complete_flow_stage_by_delivery(
                        organization_id=stage.organization_id,
                        project_id=stage.project_id,
                        delivery_id=stage.delivery_id,
                        reply_sequence=message.sequence,
                        now=now,
                        target_chat_session_id=run.target_chat_session_id,
                        agent_public_id=str(snapshot.get("agent_public_id") or ""),
                    )
                    if isinstance(completed, dict):
                        recovered.append(completed)
                        if len(recovered) == batch_limit:
                            break
        return recovered

    def apply_fail_flow_stage_in_session(
        self,
        session,
        *,
        stage: ProjectRoutineRunStage,
        run: ProjectRoutineRun,
        code: str,
        message: str,
        now: float,
        actor_kind: str = "system",
        actor_id: str = "routine_runner",
    ) -> dict[str, Any]:
        """Shared transactional fail policy for normal and runtime entry points.

        The caller must have locked the run stage and run rows and commits the
        surrounding transaction. Applies retry/backoff vs terminal run failure,
        appends the hash-chained run events, and activates the next queued run.
        """
        snapshot = dict(stage.stage_snapshot or {})
        retry = dict(snapshot.get("retry_policy") or {})
        max_attempts = int(retry.get("max_attempts", 2) or 2)
        backoff = int(retry.get("backoff_seconds", 60) or 0)
        old_delivery = stage.delivery_id
        stage.error_code = str(code)[:80]
        stage.error = str(message or "")
        stage.updated_at = now
        if stage.attempt < max_attempts:
            if old_delivery is not None:
                old_queue_row = session.get(AgentRuntimeQueueItem, old_delivery)
                if old_queue_row is not None and old_queue_row.status in ("pending", "delivered"):
                    old_queue_row.status = "cancelled"
            stage.status = "ready"
            stage.waiting_reason = "retry_backoff"
            stage.not_before = now + backoff
            stage.delivery_id = None
            run.status = "waiting"
            run.waiting_reason = "retry_backoff"
            run.updated_at = now
            self._append_run_event(
                session,
                run,
                "stage.retry_scheduled",
                actor_kind=actor_kind,
                actor_id=actor_id,
                stage_key=stage.stage_key,
                payload={
                    "attempt": stage.attempt,
                    "next_attempt": stage.attempt + 1,
                    "old_delivery_id": str(old_delivery) if old_delivery else None,
                    "not_before": stage.not_before,
                    "code": str(code)[:80],
                },
                now=now,
            )
            return {**self._run_dict(run), "retry_scheduled": True}
        stage.status = "failed"
        stage.waiting_reason = ""
        run.status = "failed"
        run.error_code = str(code)[:80]
        run.error = str(message or "")
        run.waiting_reason = ""
        run.updated_at = now
        self._append_run_event(
            session,
            run,
            "stage.failed",
            actor_kind=actor_kind,
            actor_id=actor_id,
            stage_key=stage.stage_key,
            payload={"attempt": stage.attempt, "code": str(code)[:80]},
            now=now,
        )
        self._append_run_event(
            session,
            run,
            "run.failed",
            actor_kind=actor_kind,
            actor_id=actor_id,
            stage_key=stage.stage_key,
            payload={"code": str(code)[:80]},
            now=now,
        )
        routine = session.get(ProjectRoutine, run.routine_id)
        if routine is not None:
            self._activate_next_queued_flow_run(
                session,
                routine,
                from_run_id=run.id,
                now=now,
            )
        return {**self._run_dict(run), "retry_scheduled": False}

    def fail_flow_stage(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        run_id: str | uuid.UUID,
        stage_id: str | uuid.UUID,
        code: str,
        message: str,
        now: float,
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            stage = session.scalar(
                select(ProjectRoutineRunStage)
                .where(
                    ProjectRoutineRunStage.organization_id == _uuid(organization_id),
                    ProjectRoutineRunStage.project_id == _uuid(project_id),
                    ProjectRoutineRunStage.run_id == _uuid(run_id),
                    ProjectRoutineRunStage.id == _uuid(stage_id),
                )
                .with_for_update()
            )
            if stage is None or stage.status in ("completed", "failed", "cancelled", "skipped"):
                return None
            run = session.scalar(
                select(ProjectRoutineRun)
                .where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.id == _uuid(run_id),
                )
                .with_for_update()
            )
            if run is None or run.status == "cancelled":
                return None
            outcome = self.apply_fail_flow_stage_in_session(
                session, stage=stage, run=run, code=code, message=message, now=now
            )
            session.commit()
            return outcome

    def get_flow_run_stages(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        run_id: str | uuid.UUID,
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            stages = session.scalars(
                select(ProjectRoutineRunStage)
                .where(
                    ProjectRoutineRunStage.organization_id == _uuid(organization_id),
                    ProjectRoutineRunStage.project_id == _uuid(project_id),
                    ProjectRoutineRunStage.run_id == _uuid(run_id),
                )
                .order_by(
                    ProjectRoutineRunStage.phase_order.asc(),
                    ProjectRoutineRunStage.stage_order.asc(),
                )
            ).all()
            return [_stage_dict(stage) for stage in stages]

    def _activate_next_queued_flow_run(
        self,
        session,
        routine: ProjectRoutine,
        *,
        from_run_id: uuid.UUID,
        now: float,
    ) -> ProjectRoutineRun | None:
        if routine.status != "active":
            return None
        next_run = session.scalar(
            select(ProjectRoutineRun)
            .where(
                ProjectRoutineRun.routine_id == routine.id,
                ProjectRoutineRun.status == "queued",
                ProjectRoutineRun.id != from_run_id,
            )
            .order_by(ProjectRoutineRun.created_at.asc(), ProjectRoutineRun.id.asc())
            .limit(1)
            .with_for_update()
        )
        if next_run is None:
            return None
        first_phase = session.scalar(
            select(ProjectRoutineRunStage)
            .where(ProjectRoutineRunStage.run_id == next_run.id)
            .order_by(
                ProjectRoutineRunStage.phase_order.asc(),
                ProjectRoutineRunStage.stage_order.asc(),
            )
            .limit(1)
        )
        if first_phase is None:
            return None
        first_phase_key = first_phase.phase_key
        stages = list(
            session.scalars(
                select(ProjectRoutineRunStage)
                .where(
                    ProjectRoutineRunStage.run_id == next_run.id,
                    ProjectRoutineRunStage.phase_order == first_phase.phase_order,
                    ProjectRoutineRunStage.phase_key == first_phase_key,
                )
                .order_by(
                    ProjectRoutineRunStage.stage_order.asc(),
                    ProjectRoutineRunStage.id.asc(),
                )
            ).all()
        )
        if not stages:
            return None
        for stage in stages:
            if stage.status == "pending":
                stage.status = "ready"
                stage.updated_at = now
        next_run.status = "running"
        next_run.started_at = next_run.started_at or now
        next_run.updated_at = now
        handoff_key = f"phase_ready:{next_run.id}:{first_phase_key}"
        if session.scalar(
            select(ProjectRoutineHandoff.id).where(
                ProjectRoutineHandoff.idempotency_key == handoff_key
            )
        ) is None:
            session.add(
                ProjectRoutineHandoff(
                    id=uuid.uuid4(),
                    organization_id=next_run.organization_id,
                    project_id=next_run.project_id,
                    run_id=next_run.id,
                    target_phase_key=first_phase_key,
                    kind="phase_ready",
                    state="pending",
                    idempotency_key=handoff_key,
                    attempts=0,
                    next_attempt_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
        self._append_run_event(
            session,
            next_run,
            "run.activated",
            payload={"after_run_id": str(from_run_id)},
            now=now,
        )
        return next_run

    def _append_run_event(
        self,
        session,
        run: ProjectRoutineRun,
        event_type: str,
        *,
        payload: dict[str, Any] | None = None,
        actor_kind: str = "system",
        actor_id: str = "system",
        stage_key: str | None = None,
        now: float,
    ) -> ProjectRoutineRunEvent:
        previous = session.scalar(
            select(ProjectRoutineRunEvent)
            .where(ProjectRoutineRunEvent.run_id == run.id)
            .order_by(ProjectRoutineRunEvent.seq.desc())
            .limit(1)
        )
        seq = int(previous.seq) + 1 if previous is not None else 1
        prev_hash = previous.event_hash if previous is not None else ""
        body = dict(payload or {})
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
        digest = hashlib.sha256((prev_hash + canonical).encode("utf-8")).hexdigest()
        event = ProjectRoutineRunEvent(
            id=uuid.uuid4(),
            organization_id=run.organization_id,
            project_id=run.project_id,
            run_id=run.id,
            seq=seq,
            event_type=event_type,
            actor_kind=actor_kind,
            actor_id=actor_id,
            stage_key=stage_key,
            payload=body,
            prev_hash=prev_hash,
            event_hash=digest,
            created_at=now,
        )
        session.add(event)
        session.flush()
        return event

    def verify_run_events(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        run_id: str | uuid.UUID,
    ) -> bool:
        with self._sessions() as session:
            events = session.scalars(
                select(ProjectRoutineRunEvent)
                .where(
                    ProjectRoutineRunEvent.organization_id == _uuid(organization_id),
                    ProjectRoutineRunEvent.project_id == _uuid(project_id),
                    ProjectRoutineRunEvent.run_id == _uuid(run_id),
                )
                .order_by(ProjectRoutineRunEvent.seq.asc())
            ).all()
            previous_hash = ""
            expected_seq = 1
            for event in events:
                if int(event.seq) != expected_seq or event.prev_hash != previous_hash:
                    return False
                canonical = json.dumps(
                    dict(event.payload or {}),
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    default=str,
                )
                digest = hashlib.sha256((previous_hash + canonical).encode("utf-8")).hexdigest()
                if event.event_hash != digest:
                    return False
                previous_hash = event.event_hash
                expected_seq += 1
            return True


def _stage_dict(stage: ProjectRoutineRunStage) -> dict[str, Any]:
    snapshot = dict(stage.stage_snapshot or {})
    return {
        "id": str(stage.id),
        "run_id": str(stage.run_id),
        "routine_id": str(stage.routine_id),
        "phase_key": stage.phase_key,
        "stage_key": stage.stage_key,
        "phase_order": stage.phase_order,
        "stage_order": stage.stage_order,
        "phase_name": stage.phase_name,
        "stage_name": stage.stage_name,
        "agent_public_id": str(snapshot.get("agent_public_id") or ""),
        "agent_name": str(snapshot.get("agent_name") or ""),
        "instructions": str(snapshot.get("instructions") or ""),
        "input_refs": list(snapshot.get("input_refs") or []),
        "output_contract": dict(snapshot.get("output_contract") or {}),
        "required": bool(snapshot.get("required", True)),
        "retry_policy": dict(snapshot.get("retry_policy") or {}),
        "timeout_seconds": snapshot.get("timeout_seconds"),
        "status": stage.status,
        "waiting_reason": stage.waiting_reason,
        "attempt": stage.attempt,
        "delivery_id": str(stage.delivery_id) if stage.delivery_id else None,
        "not_before": _iso(stage.not_before),
        "dispatched_at": _iso(stage.dispatched_at),
        "delivered_at": _iso(stage.delivered_at),
        "started_at": _iso(stage.started_at),
        "expires_at": _iso(stage.expires_at),
        "completed_at": _iso(stage.completed_at),
        "error_code": stage.error_code,
        "error": stage.error,
        "result_artifact_id": str(stage.result_artifact_id) if stage.result_artifact_id else None,
        "result_message_sequence": stage.result_message_sequence,
    }
