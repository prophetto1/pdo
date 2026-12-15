"""Project-scoped routines and durable run history.

A routine is a recurring project task owned by a project agent. It dispatches
into an existing project room through the ordinary agent queue; it is not a
chat `ScheduleStore` entry and it never creates a room, attachment, or runtime.
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime
from typing import Any, Iterable

from sqlalchemy import (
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
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.routine_schedule import compute_next_run, latest_due_slot
from app.stores.agent_queue import AgentRuntimeQueueItem
from app.stores.base import Base
from app.stores.identity_db import ChatMessage, ChatSession, Project


ROUTINE_STATUSES = ("active", "paused", "cancelled")
RUN_STATUSES = ("queued", "completed", "failed", "cancelled")
RUN_TRIGGERS = ("schedule", "manual")
DEFAULT_ROUTINE_STATUSES = ("active", "paused")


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
            "status IN ('queued', 'completed', 'failed', 'cancelled')",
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
    ) -> dict[str, Any]:
        created_at = _now() if now is None else now
        row = ProjectRoutine(
            organization_id=_uuid(organization_id),
            project_id=_uuid(project_id),
            target_chat_session_id=_uuid(target_chat_session_id),
            agent_definition_id=_uuid(agent_definition["id"]),
            agent_public_id=str(agent_definition["public_id"]),
            agent_name=str(agent_definition["name"]),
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
        with self._lock, self._sessions() as session:
            try:
                session.add(row)
                session.commit()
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
        now: float | None = None,
    ) -> bool:
        timestamp = _now() if now is None else now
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
                return False
            row.status = "cancelled"
            row.next_run_at = None
            row.updated_at = timestamp
            run_ids = session.scalars(
                select(ProjectRoutineRun.id).where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.routine_id == _uuid(routine_id),
                    ProjectRoutineRun.status == "queued",
                )
            ).all()
            session.execute(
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
            return True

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
                run = self._pending_run(
                    routine,
                    trigger="schedule",
                    scheduled_for=scheduled_for,
                    request_key=None,
                )
                session.add(run)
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
            run = self._pending_run(routine, trigger=trigger, scheduled_for=None, request_key=key)
            session.add(run)
            try:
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
            run = session.scalar(
                select(ProjectRoutineRun).where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.routine_id == _uuid(routine_id),
                    ProjectRoutineRun.id == _uuid(run_id),
                )
            )
            return self._run_dict(run) if run is not None else None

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
                select(
                    ProjectRoutineRun,
                    ChatSession.session_hash,
                    ChatSession.title,
                )
                .join(
                    ChatSession,
                    ChatSession.id == ProjectRoutineRun.target_chat_session_id,
                )
                .where(
                    ProjectRoutineRun.organization_id == _uuid(organization_id),
                    ProjectRoutineRun.project_id == _uuid(project_id),
                    ProjectRoutineRun.routine_id == _uuid(routine_id),
                )
                .order_by(ProjectRoutineRun.created_at.desc())
                .limit(max(1, min(limit, 100)))
            ).all()
            payload = []
            for run, session_hash, title in rows:
                item = self._run_dict(run)
                item["target_session_hash"] = session_hash
                item["target_room_title"] = title
                payload.append(item)
            return payload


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
            "status": row.status,
            "next_run_at": _iso(row.next_run_at),
            "last_run_at": _iso(row.last_run_at),
            "last_error": row.last_error,
            "last_error_at": _iso(row.last_error_at),
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    def _run_dict(self, row: ProjectRoutineRun) -> dict[str, Any]:
        return {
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
            "delivery_id": str(row.id),
        }
