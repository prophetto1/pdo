"""DB-backed agent runtime queue store."""

from __future__ import annotations

import threading
import time
import uuid
import logging

from alembic.util import CommandError
from sqlalchemy import CheckConstraint, FetchedValue, Float, ForeignKey, Index, Integer, SmallInteger, String, Uuid, and_, select, update, cast, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.database import code_migration_revisions_since, create_database_engine, normalize_database_url
from app.stores.base import Base
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.runtime.tool_deadlines import OwnedQueueTransaction

log = logging.getLogger(__name__)


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))



TOOL_COLUMNS = (
    "file_tool_version", "file_tool_request_id", "file_tool_request_digest",
    "file_tool_original_issuer_user_id", "file_tool_issuer_user_id",
    "file_tool_original_source_message_db_id", "file_tool_source_message_db_id",
    "file_tool_source_message_uid", "file_tool_source_message_sequence", "file_tool_runtime_session_id",
)
TOOL_ENVELOPE = "(payload->'pdo_file_tool_v1')"
TOOL_STATE = f"({TOOL_ENVELOPE}->'state')"
TOOL_EVENTS = f"({TOOL_ENVELOPE}->'events')"
TOOL_ACTIVE = f"file_tool_version=1 AND {TOOL_STATE}->>'phase' IN ('pre_lease','active_lease')"
TOOL_PENDING = (f"file_tool_version=1 AND {TOOL_STATE}->>'phase'='terminal' "
                f"AND {TOOL_EVENTS}->-1->'projection'->>'status'='pending'")
# A row-valued PostgreSQL projection also works at 0056, where the additive
# column is absent. Historical payload metadata never selects the typed path.
ORDINARY_QUEUE_ROW = text("(to_jsonb(agent_runtime_queue_items)->>'file_tool_version') IS NULL")

SCHEMA_SIGNATURE_SQL = """
    SELECT encode(sha256(convert_to(string_agg(kind || chr(31) || name || chr(31) || definition,
                 chr(30) ORDER BY kind COLLATE "C", name COLLATE "C"), 'UTF8')), 'hex')
    FROM (
      SELECT 'constraint' AS kind, conname::text AS name, pg_get_constraintdef(oid) AS definition
      FROM pg_constraint WHERE conrelid='agent_runtime_queue_items'::regclass AND conname=ANY(:constraints)
      UNION ALL
      SELECT 'index', c.relname::text, pg_get_indexdef(i.indexrelid)
      FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
      WHERE i.indrelid='agent_runtime_queue_items'::regclass AND c.relname=ANY(:indexes)
    ) AS shape
"""


def file_tool_checks():
    x, s, e = TOOL_ENVELOPE, TOOL_STATE, TOOL_EVENTS
    current = {"file_tool_issuer_user_id", "file_tool_source_message_db_id"}
    ordinary = " AND ".join(f"{key} IS NULL" for key in TOOL_COLUMNS)
    typed = " AND ".join(f"{key} IS NOT NULL" for key in TOOL_COLUMNS[1:] if key not in current)
    lease_keys = ("lease_id", "lease_owner_epoch", "lease_started_at", "lease_expires_at", "call_observed_at")
    keys = ("state_version", "accepted_at", "authorization_expires_at", "phase", "status", "next_deadline_at",
            *lease_keys, "terminal_reason")
    null_lease = " AND ".join(f"{s}->'{k}'='null'::jsonb" for k in lease_keys)
    def numeric(k):
        return f"({s}->>'{k}')::numeric"
    def number(k):
        return f"jsonb_typeof({s}->'{k}')='number'"
    auth, accepted = numeric("authorization_expires_at"), numeric("accepted_at")
    started, expires, observed = (numeric(k) for k in lease_keys[2:])
    uuid_pattern = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
    lease = " AND ".join([
        *(f"{s}->>'{k}' ~ '{uuid_pattern}'" for k in lease_keys[:2]), *(number(k) for k in lease_keys[2:]),
        f"{started}>={accepted}", f"{observed}={started}",
        f"{expires}=least({auth},{started}+5)", f"{expires}>{started}",
    ])
    phase, status, reason = (f"{s}->>'{k}'" for k in ("phase", "status", "terminal_reason"))
    null_reason = f"{s}->'terminal_reason'='null'::jsonb"
    deadline = f"{s}->'next_deadline_at'"
    pre = (f"{phase}='pre_lease' AND {status}='queued' AND {null_lease} "
           f"AND {deadline}={s}->'authorization_expires_at' AND {null_reason}")
    active = (f"{phase}='active_lease' AND {status} IN ('starting','running') AND {lease} "
              f"AND {deadline}={s}->'lease_expires_at' AND {null_reason}")
    reasons = "('tool.authorization_expired','tool.authorization_revoked','tool.execution_interrupted','tool.unavailable','tool.read_failed')"
    terminal = (f"{phase}='terminal' AND {deadline}='null'::jsonb AND (({null_lease}) OR ({lease})) AND "
                f"(({status}='completed' AND {null_reason} AND ({lease})) OR "
                f"({status}='cancelled' AND {reason}='tool.cancelled') OR ({status}='failed' AND {reason} IN {reasons}))")
    predicates = {
        "ck_ft_current_identity": "(file_tool_issuer_user_id IS NULL OR file_tool_issuer_user_id=file_tool_original_issuer_user_id) "
                                  "AND (file_tool_source_message_db_id IS NULL OR file_tool_source_message_db_id=file_tool_original_source_message_db_id)",
        "ck_ft_scalar_identity": "file_tool_request_digest ~ '^[0-9a-f]{64}$' AND file_tool_source_message_sequence BETWEEN 0 AND 2147483647 "
                                 "AND file_tool_runtime_session_id ~ '^rt_[0-9a-f]{32}$' AND agent_name ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$' "
                                 "AND channel ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$'",
        "ck_ft_envelope": (f"jsonb_typeof(payload)='object' AND NOT(payload ? 'pdo_submission_v1') AND jsonb_typeof({x})='object' "
                           f"AND {x}->>'schema'='pdo.file-tool-state.v1' AND jsonb_typeof({x}->'issuance')='object' AND jsonb_typeof({s})='object' "
                           f"AND jsonb_typeof({e})='array' AND jsonb_array_length({e}) BETWEEN 1 AND 4"),
        "ck_ft_query_state": " AND ".join([
            *(f"{s} ? '{k}'" for k in keys), number("state_version"), f"{s}->>'state_version' ~ '^[1-4]$'",
            f"{numeric('state_version')}=jsonb_array_length({e})", number("accepted_at"), number("authorization_expires_at"),
            f"{accepted}>=0", f"{auth}={accepted}+300", f"(({pre}) OR ({active}) OR ({terminal}))",
        ]),
    }
    return {"ck_ft_provenance": f"COALESCE(({ordinary}) OR (file_tool_version=1 AND {typed}),FALSE)",
            **{name: f"file_tool_version IS NULL OR COALESCE(({predicate}),FALSE)" for name, predicate in predicates.items()}}


# Each entry lists index name, key expressions, uniqueness and the exact partial predicate.
TOOL_INDEXES = (
    ("uq_ft_request", ("organization_id","chat_session_id","file_tool_original_issuer_user_id","file_tool_request_id"), True, "file_tool_version=1"),
    ("uq_ft_source", ("file_tool_original_source_message_db_id",), True, "file_tool_version=1"),
    ("uq_ft_source_uid", ("chat_session_id","file_tool_source_message_uid"), True, "file_tool_version=1"),
    ("uq_ft_call", (f"({TOOL_ENVELOPE}->'issuance'->>'tool_call_id')",), True, "file_tool_version=1"),
    ("uq_ft_active_runtime", ("file_tool_runtime_session_id",), True, TOOL_ACTIVE),
    ("ix_ft_due", (f"(({TOOL_STATE}->>'next_deadline_at')::numeric)", "id"), False, TOOL_ACTIVE),
    ("ix_ft_snapshot", ("organization_id","chat_session_id","created_at","id"), False, "file_tool_version=1"),
    ("ix_ft_source_fk", ("file_tool_source_message_db_id",), False, "file_tool_source_message_db_id IS NOT NULL AND file_tool_version=1"),
    ("ix_ft_issuer_fk", ("file_tool_issuer_user_id",), False, "file_tool_issuer_user_id IS NOT NULL AND file_tool_version=1"),
    ("ix_ft_projection_pending", ("created_at","id"), False, TOOL_PENDING),
)


class AgentRuntimeQueueItem(Base):
    __tablename__ = "agent_runtime_queue_items"
    __table_args__ = (
        *(CheckConstraint(sql, name=name) for name, sql in file_tool_checks().items()),
        *(Index(name, *(text(key) for key in keys), unique=unique, postgresql_where=text(predicate))
          for name, keys, unique, predicate in TOOL_INDEXES),
    )
    # Ordinary queue writes must also work while an installation still has 0056.
    __mapper_args__ = {"eager_defaults": False}

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    chat_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), ForeignKey("chat_sessions.id", ondelete="CASCADE"), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(120), nullable=False)
    channel: Mapped[str] = mapped_column(String(80), nullable=False, default="general")
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)
    delivered_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    acked_at: Mapped[float | None] = mapped_column(Float, nullable=True)
    file_tool_version: Mapped[int | None] = mapped_column(SmallInteger, deferred=True, server_default=FetchedValue())
    file_tool_request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), deferred=True, server_default=FetchedValue())
    file_tool_request_digest: Mapped[str | None] = mapped_column(String(64), deferred=True, server_default=FetchedValue())
    file_tool_original_issuer_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), deferred=True, server_default=FetchedValue())
    file_tool_issuer_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), ForeignKey("users.id", name="fk_ft_current_issuer", ondelete="SET NULL"), deferred=True, server_default=FetchedValue())
    file_tool_original_source_message_db_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), deferred=True, server_default=FetchedValue())
    file_tool_source_message_db_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), ForeignKey("chat_messages.id", name="fk_ft_current_source", ondelete="SET NULL"), deferred=True, server_default=FetchedValue())
    file_tool_source_message_uid: Mapped[uuid.UUID | None] = mapped_column(Uuid(), deferred=True, server_default=FetchedValue())
    file_tool_source_message_sequence: Mapped[int | None] = mapped_column(Integer, deferred=True, server_default=FetchedValue())
    file_tool_runtime_session_id: Mapped[str | None] = mapped_column(String(64), deferred=True, server_default=FetchedValue())


class SqlAlchemyAgentQueueStore:
    def __init__(self, database_url: str | Engine):
        if isinstance(database_url, Engine):
            self._engine = database_url
        else:
            url = normalize_database_url(database_url)
            if not url:
                raise ValueError("database_url is required")
            self._engine = create_database_engine(url)
        self._sessions = sessionmaker(bind=self._engine, autoflush=False, expire_on_commit=False, future=True)
        self._lock = threading.Lock()

    @property
    def transaction_engine(self) -> Engine:
        return self._engine

    def enqueue_in_transaction(self, db: Session, *, delivery_id, organization_id,
                               chat_session_id, agent_name, payload, channel,
                               owned_transaction: OwnedQueueTransaction | None = None):
        if owned_transaction is None:
            # Preserve the ordinary message owner's exact Engine-bound path.
            if db.get_bind() is not self._engine or not db.in_transaction():
                raise ValueError("Queue append requires the message owner's active transaction")
        else:
            from app.runtime.tool_deadlines import OwnedQueueTransaction

            # No duck-typed/caller boolean grant: only the current owner's exact
            # ephemeral Session/Connection/transaction capability may extend it.
            if type(owned_transaction) is not OwnedQueueTransaction:
                raise ValueError("Queue append requires an owned transaction")
            owned_transaction.validate(db, self._engine)
        row = AgentRuntimeQueueItem(id=_uuid(delivery_id), organization_id=_uuid(organization_id),
            chat_session_id=_uuid(chat_session_id), agent_name=agent_name,
            payload=dict(payload), channel=channel)
        db.add(row)
        db.flush()
        return row

    @staticmethod
    def _exact(item_id, agent_name, organization_id, chat_session_id):
        return (AgentRuntimeQueueItem.id == _uuid(item_id),
                AgentRuntimeQueueItem.agent_name == str(agent_name),
                AgentRuntimeQueueItem.organization_id == _uuid(organization_id),
                AgentRuntimeQueueItem.chat_session_id == _uuid(chat_session_id))

    def get_delivery_for_runtime(self, item_id, runtime, *, pending_only=False):
        """Read the authoritative row before dispatch; validate ordinary receipt provenance."""
        from app.stores.messages_db import ChatSubmissionReceipt
        from app.stores.identity_db import ChatSession
        from app.stores.session_chats_db import ProjectSession, ProjectSessionChat
        from app.schemas.chat_submissions import delivery_id
        from app.stores.repository_catalog_db import RepositoryAttachment
        try:
            conditions = self._exact(item_id, runtime["actor_id"], runtime["organization_id"], runtime["chat_session_id"])
        except (KeyError, ValueError, TypeError):
            return None
        with self._sessions() as db:
            row = db.scalar(select(AgentRuntimeQueueItem).where(ORDINARY_QUEUE_ROW, *conditions,
                AgentRuntimeQueueItem.status.in_(["pending"] if pending_only else ["pending", "delivered"])))
            if row is None:
                return None
            if row.channel.startswith("routine:") and self._routine_delivery_was_cancelled(db, row):
                return None
            marker = row.payload.get("pdo_submission_v1") if isinstance(row.payload, dict) else None
            if marker is not None:
                if not isinstance(marker, dict):
                    return None
                try:
                    receipt = db.get(ChatSubmissionReceipt, _uuid(marker.get("receipt_id")))
                except (ValueError, TypeError, AttributeError):
                    return None
                if (receipt is None or receipt.organization_id != row.organization_id
                        or str(receipt.project_id) != str(runtime.get("project_id"))
                        or receipt.parent_chat_session_id != row.chat_session_id
                        or receipt.chat_session_id != row.chat_session_id
                        or receipt.channel != row.channel
                        or marker.get("source_message_uid") != str(receipt.source_message_uid)
                        or type(marker.get("source_message_sequence")) is not int
                        or marker.get("source_message_sequence") != receipt.source_message_sequence
                        or (receipt.source_message_db_id is not None
                            and marker.get("source_message_db_id") != str(receipt.source_message_db_id))
                        or (pending_only and receipt.source_message_db_id is None)
                        or delivery_id(receipt.id, row.agent_name) != row.id
                        or {"agent_public_id": row.agent_name, "delivery_id": str(row.id)} not in receipt.deliveries):
                    return None
                try:
                    attachment = db.get(RepositoryAttachment, _uuid(runtime.get("repository_attachment_id")))
                except (ValueError, TypeError, AttributeError):
                    return None
                if (attachment is None or attachment.state != "active"
                        or attachment.organization_id != receipt.organization_id
                        or attachment.project_id != receipt.project_id
                        or attachment.chat_session_id != row.chat_session_id
                        or str(attachment.repository_id) != runtime.get("repository_id")):
                    return None
                chat = db.get(ChatSession, row.chat_session_id)
                main = db.execute(select(ProjectSessionChat, ProjectSession).join(ProjectSession,
                    ProjectSession.id == ProjectSessionChat.project_session_id).where(
                    ProjectSessionChat.chat_session_id == row.chat_session_id,
                    ProjectSessionChat.is_main.is_(True), ProjectSessionChat.is_open.is_(True),
                    ProjectSession.organization_id == row.organization_id,
                    ProjectSession.project_id == receipt.project_id,
                    ProjectSession.status == "active", ProjectSession.archived_at.is_(None))).first()
                if (chat is None or chat.status != "active" or chat.archived_at is not None or main is None
                        or main[1].session_hash != chat.session_hash
                        or chat.organization_id != receipt.organization_id or chat.project_id != receipt.project_id
                        or runtime.get("selected_chat_session_id") not in (None, str(row.chat_session_id))
                        or runtime.get("project_session_id") not in (None, str(main[1].id))
                        or ((runtime.get("project_session_id") is None) != (runtime.get("selected_chat_session_id") is None))):
                    return None
            return self._dict(row)

    def pending_submissions(self, runtime, *, limit=50):
        from app.stores.messages_db import ChatSubmissionReceipt
        with self._sessions() as db:
            ids = db.scalars(select(AgentRuntimeQueueItem.id).join(ChatSubmissionReceipt,
                AgentRuntimeQueueItem.payload["pdo_submission_v1"]["receipt_id"].astext == cast(ChatSubmissionReceipt.id, String))
                .where(ORDINARY_QUEUE_ROW, *self._exact_scope(runtime), AgentRuntimeQueueItem.status == "pending",
                       ChatSubmissionReceipt.source_message_db_id.is_not(None))
                .order_by(AgentRuntimeQueueItem.created_at, AgentRuntimeQueueItem.id).limit(limit)).all()
        return [row for item_id in ids
                if (row := self.get_delivery_for_runtime(item_id, runtime, pending_only=True)) is not None]

    @staticmethod
    def _exact_scope(runtime):
        return (AgentRuntimeQueueItem.agent_name == runtime["actor_id"],
                AgentRuntimeQueueItem.organization_id == _uuid(runtime["organization_id"]),
                AgentRuntimeQueueItem.chat_session_id == _uuid(runtime["chat_session_id"]))

    @staticmethod
    def _routine_delivery_was_cancelled(db: Session, row: AgentRuntimeQueueItem) -> bool:
        from app.stores.routines_db import ProjectRoutineRun, ProjectRoutineRunStage

        status_query = select(ProjectRoutineRun.status).where(
            ProjectRoutineRun.organization_id == row.organization_id,
            ProjectRoutineRun.target_chat_session_id == row.chat_session_id,
        )
        status = db.scalar(status_query.where(ProjectRoutineRun.id == row.id))
        if status is not None:
            return status == "cancelled"
        flow_run_id = db.scalar(
            select(ProjectRoutineRunStage.run_id).where(
                ProjectRoutineRunStage.delivery_id == row.id,
                ProjectRoutineRunStage.organization_id == row.organization_id,
            )
        )
        if flow_run_id is None:
            return False
        return db.scalar(status_query.where(ProjectRoutineRun.id == flow_run_id)) == "cancelled"

    @staticmethod
    def _routine_enqueue_allowed(db: Session, channel: str, organization_id: str | uuid.UUID) -> bool:
        namespace, _, identifier = (channel or "").partition(":")
        if namespace != "routine":
            return True
        try:
            routine_id = _uuid(identifier)
        except ValueError:
            return True
        from app.stores.routines_db import ProjectRoutine

        # Serialize enqueue with the Cancel transaction on this definition.
        status = db.scalar(
            select(ProjectRoutine.status)
            .where(ProjectRoutine.id == routine_id, ProjectRoutine.organization_id == _uuid(organization_id))
            .with_for_update()
        )
        return status is not None and status != "cancelled"

    def enqueue(self, organization_id: str | uuid.UUID, chat_session_id: str | uuid.UUID, agent_name: str, payload: dict, channel: str = "general", delivery_id: str | uuid.UUID | None = None) -> dict | None:
        with self._lock, self._sessions() as session:
            if delivery_id is not None:
                if not self._routine_enqueue_allowed(session, channel, organization_id):
                    return None
                item_id = _uuid(delivery_id)
                existing = session.get(AgentRuntimeQueueItem, item_id)
                if existing is not None:
                    if (
                        existing.organization_id != _uuid(organization_id)
                        or existing.chat_session_id != _uuid(chat_session_id)
                        or existing.agent_name != agent_name
                    ):
                        raise ValueError("delivery id belongs to a different queue scope")
                    if str(channel or "").startswith("routine:"):
                        log.info("routine.queue.enqueued run_id=%s delivery_id=%s replay=true", item_id, item_id)
                    return self._dict(existing)
            row_kwargs = {
                "organization_id": _uuid(organization_id),
                "chat_session_id": _uuid(chat_session_id),
                "agent_name": agent_name,
                "payload": dict(payload),
                "channel": channel or "general",
            }
            if delivery_id is not None:
                row_kwargs["id"] = _uuid(delivery_id)
            row = AgentRuntimeQueueItem(**row_kwargs)
            session.add(row)
            commit_error: Exception | None = None
            try:
                session.commit()
            except IntegrityError as exc:
                commit_error = exc
                session.rollback()
            if commit_error is not None:
                if delivery_id is None:
                    raise commit_error
                existing = session.get(AgentRuntimeQueueItem, _uuid(delivery_id))
                if existing is None:
                    raise commit_error
                if str(channel or "").startswith("routine:"):
                    log.info("routine.queue.enqueued run_id=%s delivery_id=%s replay=true", delivery_id, delivery_id)
                return self._dict(existing)
            if str(channel or "").startswith("routine:"):
                log.info("routine.queue.enqueued run_id=%s delivery_id=%s replay=false", row.id, row.id)
            return self._dict(row)

    def pending_or_active(self, agent_name: str, *, organization_id: str | uuid.UUID, chat_session_id: str | uuid.UUID, limit: int = 50) -> list[dict]:
        """Return non-acked items for an agent/board scope for reconnect replay.

        Returned items include both pending and previously delivered-but-unacked rows
        so disconnect/reconnect runtimes retain in-flight events until explicit ack.
        """
        ws = _uuid(organization_id)
        sid = _uuid(chat_session_id)
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(AgentRuntimeQueueItem)
                .where(
                    ORDINARY_QUEUE_ROW,
                    AgentRuntimeQueueItem.agent_name == agent_name,
                    AgentRuntimeQueueItem.organization_id == ws,
                    AgentRuntimeQueueItem.chat_session_id == sid,
                    and_(
                        AgentRuntimeQueueItem.status.in_(["pending", "delivered"]),
                        AgentRuntimeQueueItem.status != "acked",
                    ),
                )
                .order_by(AgentRuntimeQueueItem.created_at, AgentRuntimeQueueItem.id)
                .limit(limit)
            ).all()
            return [self._dict(row) for row in rows]

    def mark_delivered_exact(
        self,
        item_id: str | uuid.UUID,
        *,
        agent_name: str,
        organization_id: str | uuid.UUID,
        chat_session_id: str | uuid.UUID,
    ) -> bool:
        with self._sessions() as session:
            changed = session.execute(update(AgentRuntimeQueueItem).where(ORDINARY_QUEUE_ROW,
                *self._exact(item_id, agent_name, organization_id, chat_session_id),
                AgentRuntimeQueueItem.status == "pending").values(status="delivered", delivered_at=time.time()))
            session.commit()
            return bool(changed.rowcount)

    def ack(
        self,
        item_id: str | uuid.UUID,
        *,
        agent_name: str,
        organization_id: str | uuid.UUID,
        chat_session_id: str | uuid.UUID,
    ) -> bool:
        with self._sessions() as session:
            conditions = self._exact(item_id, agent_name, organization_id, chat_session_id)
            changed = session.execute(update(AgentRuntimeQueueItem).where(ORDINARY_QUEUE_ROW, *conditions,
                AgentRuntimeQueueItem.status.in_(["pending", "delivered", "completed", "cancelled"]))
                .values(status="acked", acked_at=time.time()))
            if changed.rowcount:
                session.commit()
                return True
            return session.scalar(select(AgentRuntimeQueueItem.id).where(ORDINARY_QUEUE_ROW, *conditions,
                AgentRuntimeQueueItem.status == "acked")) is not None

    def _dict(self, row: AgentRuntimeQueueItem) -> dict:
        return {
            "id": str(row.id),
            "organization_id": str(row.organization_id),
            "chat_session_id": str(row.chat_session_id),
            "agent_name": row.agent_name,
            "channel": row.channel,
            "payload": row.payload,
            "status": row.status,
            "created_at": row.created_at,
            "delivered_at": row.delivered_at,
            "acked_at": row.acked_at,
        }

    def file_tool_schema_ready(self):
        from sqlalchemy.exc import SQLAlchemyError
        try:
            return self._inspect_file_tool_schema()
        except (CommandError, SQLAlchemyError, KeyError, ValueError):
            return False

    def owns_file_tool_message(self, chat, sequence):
        """Guard ordinary callbacks even when a retained feature is disabled or at 0056."""
        from sqlalchemy import or_
        from app.stores.identity_db import ChatMessage
        sid = _uuid(chat)
        with self._sessions() as db:
            mid = db.scalar(select(ChatMessage.id).where(ChatMessage.chat_session_id == sid, ChatMessage.sequence == sequence))
            if mid is None:
                return False
            # Read the table's typed column, never a similarly named payload
            # field. row_to_json remains compatible with the 0056 table shape.
            needle = {"pdo_file_tool_v1":{"events":[{"projection":{"status":"written","message_db_id":str(mid),
                                                                    "message_sequence":sequence}}]}}
            rows = db.scalars(select(AgentRuntimeQueueItem.id).where(
                AgentRuntimeQueueItem.chat_session_id == sid,
                text("(to_jsonb(agent_runtime_queue_items)->>'file_tool_version')='1'"),
                or_(text("(to_jsonb(agent_runtime_queue_items)->>'file_tool_original_source_message_db_id')=:source_id"),
                    AgentRuntimeQueueItem.payload.contains(needle))).params(source_id=str(mid)).limit(2)).all()
            if not rows:
                return False
            if len(rows) != 1:
                raise ValueError("ambiguous typed message relation")
            row = db.scalar(self.tool_query().where(AgentRuntimeQueueItem.id == rows[0]))
            env = self.decode_file_tool(row)
            if (row.file_tool_original_source_message_db_id == mid and row.file_tool_source_message_sequence == sequence
                    or any(str(mid) == item.projection.message_db_id and item.projection.message_sequence == sequence
                           for item in env.events)):
                return True
            raise ValueError("inconsistent typed message relation")

    def _inspect_file_tool_schema(self):
        from sqlalchemy import inspect
        import hashlib
        table = AgentRuntimeQueueItem.__tablename__
        with self._engine.connect() as connection:
            revisions = connection.scalars(text("SELECT version_num FROM pdo_alembic_version")).all()
            # Later packaged migrations can retain the 0057 schema. Verify its
            # actual structure below even when the migration lineage is known.
            if len(revisions) != 1 or revisions[0] not in code_migration_revisions_since("20261203_0057"):
                return False
            catalog = inspect(connection)
            columns = {col["name"]: col for col in catalog.get_columns(table)}
            expected = AgentRuntimeQueueItem.__table__.columns
            if not all(key in columns and columns[key]["nullable"] and
                       columns[key]["type"].compile(dialect=connection.dialect) == expected[key].type.compile(dialect=connection.dialect)
                       for key in TOOL_COLUMNS):
                return False
            if not set(file_tool_checks()).issubset({c["name"] for c in catalog.get_check_constraints(table)}):
                return False
            indexes = {i["name"]: i for i in catalog.get_indexes(table)}
            if not all(name in indexes and bool(indexes[name]["unique"]) == unique and
                       indexes[name].get("dialect_options", {}).get("postgresql_where") and
                       tuple(c for c in indexes[name]["column_names"] if c is not None) == tuple(k for k in keys if k.isidentifier())
                       for name, keys, unique, _ in TOOL_INDEXES):
                return False
            fks = {fk["name"]: fk for fk in catalog.get_foreign_keys(table)}
            for name, source, target in (("fk_ft_current_source", "file_tool_source_message_db_id", "chat_messages"),
                                         ("fk_ft_current_issuer","file_tool_issuer_user_id", "users")):
                fk = fks.get(name, {})
                if (fk.get("referred_table") != target or fk.get("referred_columns") != ["id"] or
                        fk.get("constrained_columns") != [source] or fk.get("options", {}).get("ondelete") != "SET NULL"):
                    return False
            guard = connection.scalar(text("""
                SELECT p.prosrc FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
                JOIN pg_class rel ON rel.oid=t.tgrelid
                WHERE rel.oid='agent_runtime_queue_items'::regclass AND t.tgname='trg_file_tool_identity_guard'
                  AND p.proname='pdo_file_tool_identity_guard' AND p.pronamespace=rel.relnamespace
                  AND t.tgtype=19 AND t.tgqual IS NULL AND t.tgenabled IN ('O','A') AND NOT t.tgisinternal
            """))
            if not guard or hashlib.sha256(guard.encode()).hexdigest() != "206cd0b60043e5d8dbb72e61e99b8db017b687c78d76c0a28b60fd5d238196ad":
                return False
            expected_signature = connection.scalar(text(
                "SELECT obj_description('pdo_file_tool_identity_guard()'::regprocedure, 'pg_proc')"))
            signature = connection.scalar(text(SCHEMA_SIGNATURE_SQL), {
                "constraints": [*file_tool_checks(), "fk_ft_current_source", "fk_ft_current_issuer"],
                "indexes": [entry[0] for entry in TOOL_INDEXES]})
            if not signature or expected_signature != "pdo.file-tool.v1:" + signature:
                return False
            return bool(connection.scalar(text(
                "SELECT NOT EXISTS (SELECT 1 FROM pg_index i JOIN pg_class c ON i.indexrelid=c.oid "
                "WHERE indrelid='agent_runtime_queue_items'::regclass AND c.relname=ANY(:names) "
                "AND NOT(indisvalid AND indisready AND indislive)) AND NOT EXISTS (SELECT 1 FROM pg_constraint "
                "WHERE conrelid='agent_runtime_queue_items'::regclass AND conname=ANY(:constraints) AND NOT convalidated)"
            ), {"names": [i[0] for i in TOOL_INDEXES], "constraints": [*file_tool_checks(), "fk_ft_current_source", "fk_ft_current_issuer"]}))

    def _owned(self, db, capability):
        from app.runtime.tool_deadlines import OwnedQueueTransaction, ToolOwnershipError
        if type(capability) is not OwnedQueueTransaction:
            raise ToolOwnershipError()
        capability.validate(db, self._engine)

    def enqueue_file_tool_in_transaction(self, db, capability, *, viewer, issuance, source, source_uid,
                                         runtime_id, digest, delivery_id, now):
        from app.runtime.tool_deadlines import ToolState
        from app.schemas.tool_results import FileToolEnvelope, StoredToolEvent, ProjectionMarker
        from dataclasses import asdict
        self._owned(db, capability)
        req = issuance.request
        row = AgentRuntimeQueueItem(
            id=delivery_id, organization_id=viewer.organization_id, chat_session_id=viewer.chat_session_id,
            agent_name=req.recipient_agent_public_id, channel=req.channel, created_at=now, status="pending",
            file_tool_version=1, file_tool_request_id=_uuid(req.request_id), file_tool_request_digest=digest,
            file_tool_original_issuer_user_id=viewer.issuer_id, file_tool_issuer_user_id=viewer.issuer_id,
            file_tool_original_source_message_db_id=source.id, file_tool_source_message_db_id=source.id,
            file_tool_source_message_uid=source_uid, file_tool_source_message_sequence=source.sequence,
            file_tool_runtime_session_id=runtime_id,
        )
        state = ToolState.accepted(now)
        event = _tool_event(row, issuance, state, now)
        envelope = FileToolEnvelope(schema="pdo.file-tool-state.v1", issuance=issuance, state=asdict(state),
                                   events=[StoredToolEvent(event=event, projection=ProjectionMarker.empty("nonterminal"))])
        row.payload = {"pdo_file_tool_v1": envelope.model_dump(by_alias=True)}
        db.add(row)
        db.flush()
        return row, envelope

    def change_file_tool(self, db, capability, row, envelope, state, now, resource=None):
        self._owned(db, capability)
        event = self._stage_file_tool_change(db, row, envelope, state, now, resource)
        db.flush()
        return event

    def change_due_file_tools(self, db, capability, changes, now):
        from sqlalchemy import column, values, update, Uuid, Integer
        from sqlalchemy.dialects.postgresql import JSONB
        from sqlalchemy.orm.attributes import set_committed_value
        from app.runtime.tool_deadlines import MAX_ACTIVE, ToolOwnershipError
        self._owned(db, capability)
        if len(changes) > MAX_ACTIVE:
            raise ToolOwnershipError()
        result = []
        updates = []
        for row, envelope, state, deadline in changes:
            if (deadline != envelope.state["next_deadline_at"] or now < deadline
                    or state.phase != "terminal" or state.status != "failed"
                    or state.terminal_reason not in ("tool.authorization_expired", "tool.execution_interrupted")):
                raise ToolOwnershipError()
            event = self._stage_file_tool_change(db, row, envelope, state, now)
            updates.append((row.id, envelope.state["state_version"], row.payload))
            # One set-based UPDATE performs every version CAS and append. Do
            # not subsequently flush the same objects one by one over the wire.
            set_committed_value(row, "payload", row.payload)
            result.append((event, deadline))
        if updates:
            table = AgentRuntimeQueueItem.__table__
            batch = values(column("id", Uuid()), column("version", Integer()), column("body", JSONB()),
                           name="expired_file_tools").data(updates)
            prior_version = table.c.payload["pdo_file_tool_v1"]["state"]["state_version"].as_integer()
            written = db.scalars(update(table).where(table.c.id == batch.c.id, text(TOOL_ACTIVE),
                                 prior_version == batch.c.version).values(payload=batch.c.body).returning(table.c.id))
            if set(written) != {item[0] for item in updates}:
                raise ToolOwnershipError()
        return result

    @staticmethod
    def _stage_file_tool_change(db, row, envelope, state, now, resource=None):
        """Use only after proving the exact owner's transaction and locking the row."""
        from app.schemas.tool_results import StoredToolEvent, ProjectionMarker, FileToolEnvelope
        from app.runtime.tool_deadlines import ToolOwnershipError
        from dataclasses import asdict
        if state.state_version != len(envelope.events) + 1 or row not in db:
            raise ToolOwnershipError()
        event = _tool_event(row, envelope.issuance, state, now, resource)
        marker = ProjectionMarker.empty(None if state.phase == "terminal" else "nonterminal")
        sequence = [*envelope.events, StoredToolEvent(event=event, projection=marker)]
        replacement = FileToolEnvelope(schema="pdo.file-tool-state.v1", issuance=envelope.issuance,
                                       state=asdict(state), events=sequence)
        row.payload = {"pdo_file_tool_v1": replacement.model_dump(by_alias=True)}
        return event

    def set_file_tool_projection(self, db, capability, row, envelope, marker):
        from app.schemas.tool_results import FileToolEnvelope, StoredToolEvent
        self._owned(db, capability)
        current = envelope.events[-1]
        if row not in db or current.projection.status != "pending" or marker.status == "pending":
            raise ValueError("invalid projection transition")
        entries = [*envelope.events[:-1], StoredToolEvent(event=current.event, projection=marker)]
        updated = FileToolEnvelope(schema="pdo.file-tool-state.v1", issuance=envelope.issuance,
                                   state=envelope.state, events=entries)
        row.payload = {"pdo_file_tool_v1": updated.model_dump(by_alias=True)}
        db.flush()

    @staticmethod
    def tool_query():
        from sqlalchemy.orm import undefer
        return select(AgentRuntimeQueueItem).options(undefer("*")).where(AgentRuntimeQueueItem.file_tool_version == 1)

    @staticmethod
    def decode_file_tool(row):
        from app.schemas.tool_results import FileToolEnvelope
        from app.tool_read_authorization import normalize_inspection_for_lookup
        if row.file_tool_version != 1 or set(row.payload) != {"pdo_file_tool_v1"}:
            raise ValueError("invalid typed row")
        envelope = FileToolEnvelope.model_validate(row.payload["pdo_file_tool_v1"])
        event = envelope.events[-1].event
        req = envelope.issuance.request
        if (row.file_tool_original_source_message_db_id is None or row.file_tool_original_issuer_user_id is None
                or req.channel != row.channel or req.request_id != str(row.file_tool_request_id)
                or event.delivery_id != str(row.id) or event.runtime_session_id != row.file_tool_runtime_session_id
                or event.agent_public_id != row.agent_name or event.source_message_id != row.file_tool_source_message_sequence
                or event.source_message_uid != str(row.file_tool_source_message_uid)
                or envelope.state["accepted_at"] != row.created_at
                or normalize_inspection_for_lookup(req, str(row.file_tool_original_issuer_user_id), envelope.issuance.origin) != row.file_tool_request_digest):
            raise ValueError("inconsistent typed row")
        return envelope


def _tool_event(row, issuance, state, now, resource=None):
    from datetime import datetime, timezone
    from app.schemas.tool_results import ToolEvent, event_uuid, safe_error
    return ToolEvent(schema_version="pdo.tool-result-event.v1", event_id=event_uuid(str(row.id), issuance.tool_call_id, state.state_version),
                     inspection_request_id=issuance.request.request_id, sequence=state.state_version,
                     **issuance.origin.origin(), source_message_id=row.file_tool_source_message_sequence,
                     source_message_uid=str(row.file_tool_source_message_uid), agent_public_id=row.agent_name,
                     runtime_session_id=row.file_tool_runtime_session_id, delivery_id=str(row.id),
                     run_id=f"delivery:{row.id}", tool_call_id=issuance.tool_call_id, tool_name="workspace_read_file",
                     status=state.status, occurred_at=datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z"),
                     resource=resource, error=safe_error(state.terminal_reason) if state.terminal_reason else None)
