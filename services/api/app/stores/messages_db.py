"""SQLAlchemy-backed scoped message + pin store (ADR-001 Phase 1)."""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base
from app.stores.identity_db import (
    ChatMessage, ChatSession, Organization, OrganizationMembership, Project,
    ProjectMembership, User, allocate_chat_message_sequence,
)
from app.schemas.chat_submissions import (
    CommittedSubmission, NormalizedSubmission, SubmissionCommitUnknown,
    SubmissionError, SubmissionScope, RECEIPT_SCHEMA, delivery_id,
)
from app.stores.session_chats_db import lock_runtime_chat_scope, runtime_scope_from_locked
from app.runtime.chat_scope import RuntimeChatScopeError
from app.runtime.routing import HumanRoutingSnapshot, classify_ordinary_input
from app.auth.tenancy import PROJECT_WRITE_ROLES
from app.group_chat import agent_participants, live_member, people_in_project, person_key, person_label

SYSTEM_MSG_TYPES = frozenset(
    {
        "system",
        "session_end",
        "session_start",
        "leave",
        "join",
        "summary",
        "session_draft",
        "session_request",
    }
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_role(
    sender: str,
    msg_type: str,
    *,
    agent_names: frozenset[str],
) -> str:
    if sender == "system" or msg_type in SYSTEM_MSG_TYPES:
        return "system"
    if sender in agent_names:
        return "agent"
    return "user"


def _parse_metadata(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _project_message_row(row: ChatMessage) -> dict[str, Any]:
    meta = _parse_metadata(row.metadata_json)
    sender = str(meta.get("sender") or row.role or "")
    text = str(meta.get("text") if meta.get("text") is not None else row.content or "")
    projected = {
        "id": row.sequence,
        "chat_session_id": str(row.chat_session_id),
        "sender": sender,
        "text": text,
        "type": meta.get("type", "chat"),
        "channel": meta.get("channel", "general"),
        "attachments": meta.get("attachments") or [],
        "uid": meta.get("uid") or str(row.id),
        "timestamp": meta.get("timestamp"),
        "time": meta.get("time") or "",
        "metadata": meta.get("metadata") or {},
        "deleted": bool(meta.get("deleted", False)),
    }
    if row.author_user_id is not None:
        projected["author"] = {"kind": "person", "key": person_key(row.chat_session_id, row.author_user_id)}
        if meta.get("queued_agent_ids"):
            projected["queued_agent_ids"] = meta["queued_agent_ids"]
    elif row.role == "agent":
        projected["author"] = {"kind": "agent"}
        if meta.get("author_actor_id"):
            projected["author"]["key"] = meta["author_actor_id"]
    if meta.get("reply_to") is not None:
        projected["reply_to"] = meta["reply_to"]
    if projected["timestamp"] is None and row.created_at is not None:
        projected["timestamp"] = row.created_at.timestamp()
    if not projected["time"] and row.created_at is not None:
        projected["time"] = row.created_at.strftime("%H:%M:%S")
    return projected


def add_scoped_timeline_message(
    message_store: "SqlAlchemyMessageStore",
    chat_session_id: str | None,
    *,
    sender: str,
    text: str,
    skip_reason: str | None = None,
    **legacy_kwargs: Any,
) -> dict | None:
    if chat_session_id is None:
        if skip_reason:
            return None
        raise ValueError("chat_session_id is required for timeline write")
    return message_store.add(chat_session_id, sender, text, **legacy_kwargs)


class ChatMessagePin(Base):
    __tablename__ = "chat_message_pins"
    __table_args__ = (
        CheckConstraint(
            "status IN ('todo', 'done')",
            name="ck_chat_message_pins_status",
        ),
        ForeignKeyConstraint(
            ["chat_session_id", "message_sequence"],
            ["chat_messages.chat_session_id", "chat_messages.sequence"],
            name="fk_chat_message_pins_message",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "chat_session_id",
            "message_sequence",
            name="uq_chat_message_pins_session_sequence",
        ),
        Index("ix_chat_message_pins_chat_session_id_status", "chat_session_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    chat_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    message_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="todo")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class ChatSubmissionReceipt(Base):
    __tablename__ = "chat_submission_receipts"
    __table_args__ = (
        UniqueConstraint("organization_id", "project_id", "parent_chat_session_id", "chat_session_id", "author_user_id", "submission_id", name="uq_chat_submission_scope_author_key"),
        ForeignKeyConstraint(["parent_chat_session_id", "organization_id", "project_id"], ["chat_sessions.id", "chat_sessions.organization_id", "chat_sessions.project_id"], name="fk_submission_parent_scope", ondelete="CASCADE"),
        ForeignKeyConstraint(["chat_session_id", "organization_id", "project_id"], ["chat_sessions.id", "chat_sessions.organization_id", "chat_sessions.project_id"], name="fk_submission_selected_scope", ondelete="CASCADE"),
        CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name="ck_submission_digest"),
        CheckConstraint("source_message_sequence >= 0", name="ck_submission_sequence"),
        CheckConstraint("jsonb_typeof(deliveries) = 'array'", name="ck_submission_deliveries"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    parent_chat_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    chat_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    author_user_id: Mapped[uuid.UUID] = mapped_column(Uuid(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    submission_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_message_db_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), ForeignKey("chat_messages.id", ondelete="SET NULL"), unique=True, nullable=True)
    source_message_uid: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    source_message_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    channel: Mapped[str] = mapped_column(String(80), nullable=False)
    deliveries: Mapped[list] = mapped_column(JSONB, nullable=False)
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FileProjectionCollision(ValueError):
    """A pending event cannot have an already committed projection row."""


class SqlAlchemyMessageStore:
    def __init__(
        self,
        database_url: str | Engine,
        *,
        agent_names: frozenset[str] | None = None,
    ):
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
        self._agent_names = agent_names or frozenset()
        self._callbacks: list[Callable[[dict], None]] = []
        self._todo_callbacks: list[Callable[[str, int, str | None], None]] = []
        self._delete_callbacks: list[Callable[[list[int]], None]] = []
        self._transcript_change_callbacks: list[Callable[[str], None]] = []

    @property
    def transaction_engine(self) -> Engine:
        return self._engine

    def append_file_inspection_source_in_transaction(self, db, owned, *, viewer, request, source_id, source_uid, now):
        from app.runtime.tool_deadlines import OwnedQueueTransaction
        if type(owned) is not OwnedQueueTransaction:
            raise ValueError("owned file transaction required")
        owned.validate(db, self._engine)
        sequence = allocate_chat_message_sequence(db, viewer.chat_session_id)
        content = "Inspect " + request.resource.path
        row = ChatMessage(id=source_id, chat_session_id=viewer.chat_session_id, sequence=sequence, role="user",
                          author_user_id=viewer.issuer_id, content=content, created_at=datetime.fromtimestamp(now, timezone.utc),
                          metadata_json=json.dumps({"uid": str(source_uid), "channel": request.channel, "text": content,
                                                   "type": "message", "sender": "user"}))
        db.add(row)
        db.flush()
        return row

    def append_tool_projection_in_transaction(self, db, owned, *, row, event, channel, now):
        from app.schemas.tool_results import projection_uuid
        from app.runtime.tool_deadlines import OwnedQueueTransaction
        if type(owned) is not OwnedQueueTransaction:
            raise ValueError("owned file transaction required")
        owned.validate(db, self._engine)
        message_id = projection_uuid(event.event_id)
        if db.get(ChatMessage, message_id, with_for_update=True) is not None:
            raise FileProjectionCollision()
        sentence = {"completed": "File inspection completed.", "failed": "File inspection failed.",
                    "cancelled": "File inspection cancelled."}[event.status]
        sequence = allocate_chat_message_sequence(db, row.chat_session_id)
        message = ChatMessage(id=message_id, chat_session_id=row.chat_session_id, sequence=sequence, role="system",
                              content=sentence, created_at=datetime.fromtimestamp(now, timezone.utc),
                              metadata_json=json.dumps({"uid": event.event_id, "channel": channel, "type": "system",
                                                       "sender": "system", "text": sentence, "metadata": {
                                                           "inspection_request_id": event.inspection_request_id,
                                                           "tool_call_id": event.tool_call_id, "delivery_id": event.delivery_id,
                                                           "event_id": event.event_id}}))
        db.add(message)
        db.flush()
        return message

    def submission_schema_ready(self) -> bool:
        """Read-only startup check; never migrate, configure or launch anything."""
        from sqlalchemy import inspect
        try:
            columns = {c["name"] for c in inspect(self._engine).get_columns("chat_sessions")}
            receipt_columns = {c["name"] for c in inspect(self._engine).get_columns("chat_submission_receipts")}
            return "next_message_sequence" in columns and set(ChatSubmissionReceipt.__table__.columns.keys()) <= receipt_columns
        except SQLAlchemyError:
            return False

    @staticmethod
    def _submission_scope(db: Session, scope: SubmissionScope, *, writing=False):
        try:
            locked = lock_runtime_chat_scope(db, organization_id=scope.organization_id,
                project_id=scope.project_id, parent_chat_session_id=scope.parent_chat_session_id,
                selected_chat_session_id=scope.chat_session_id)
            current = runtime_scope_from_locked(locked)
        except RuntimeChatScopeError as exc:
            raise SubmissionError("message.scope_not_found") from exc
        if current is None:
            raise SubmissionError("message.scope_not_found")
        if current.is_main is False:
            raise SubmissionError("message.child_scope_unsupported")
        if (current.is_main is not True or scope.chat_session_id != scope.parent_chat_session_id
                or current.session_hash != scope.public_origin.session_hash
                or current.chat_hash != scope.public_origin.chat_hash):
            raise SubmissionError("message.scope_not_found")
        user = db.get(User, scope.user_id, populate_existing=True)
        org = db.get(Organization, scope.organization_id, populate_existing=True)
        project = db.get(Project, scope.project_id, populate_existing=True)
        membership = db.scalar(select(OrganizationMembership).where(
            OrganizationMembership.organization_id == scope.organization_id,
            OrganizationMembership.user_id == scope.user_id, OrganizationMembership.status == "active"))
        project_member = db.scalar(select(ProjectMembership).where(
            ProjectMembership.organization_id == scope.organization_id,
            ProjectMembership.project_id == scope.project_id,
            ProjectMembership.user_id == scope.user_id, ProjectMembership.status == "active").with_for_update(read=True))
        if (user is None or user.status != "active" or org is None or org.status != "active"
                or project is None or project.status != "active" or membership is None or project_member is None
                or org.public_id != scope.public_origin.organization_public_id
                or project.project_public_id != scope.public_origin.project_public_id
                or project.organization_id != scope.organization_id):
            raise SubmissionError("message.scope_not_found")
        if writing and project_member.role not in PROJECT_WRITE_ROLES:
            raise SubmissionError("message.write_denied")
        return current, user

    @staticmethod
    def _submission_query(scope: SubmissionScope, submission_id):
        return select(ChatSubmissionReceipt).where(
            ChatSubmissionReceipt.organization_id == scope.organization_id,
            ChatSubmissionReceipt.project_id == scope.project_id,
            ChatSubmissionReceipt.parent_chat_session_id == scope.parent_chat_session_id,
            ChatSubmissionReceipt.chat_session_id == scope.chat_session_id,
            ChatSubmissionReceipt.author_user_id == scope.user_id,
            ChatSubmissionReceipt.submission_id == uuid.UUID(str(submission_id)))

    @staticmethod
    def _receipt(row, scope):
        return {"type": "message.submit.accepted", "schema_version": RECEIPT_SCHEMA,
            **scope.public_origin.origin(), "submission_id": str(row.submission_id),
            "state": "committed" if row.source_message_db_id else "deleted",
            "source_message_id": row.source_message_sequence,
            "source_message_uid": str(row.source_message_uid),
            "deliveries": list(row.deliveries), "committed_at": row.committed_at.astimezone(timezone.utc).isoformat()}

    def get_submission_status(self, *, scope: SubmissionScope, submission_id):
        with self._sessions() as db:
            self._submission_scope(db, scope)
            row = db.scalar(self._submission_query(scope, submission_id))
            return self._receipt(row, scope) if row else None

    def get_submission_for_message(self, chat_session_id, sequence):
        """Real FK join only. Projected metadata/UID cannot suppress legacy routing."""
        with self._sessions() as db:
            row = db.scalar(select(ChatSubmissionReceipt).join(ChatMessage,
                ChatSubmissionReceipt.source_message_db_id == ChatMessage.id).where(
                ChatMessage.chat_session_id == uuid.UUID(str(chat_session_id)),
                ChatMessage.sequence == sequence,
                ChatSubmissionReceipt.chat_session_id == ChatMessage.chat_session_id))
            return str(row.id) if row else None

    @staticmethod
    def _routing_candidates(db, scope, current, snapshot):
        from app.stores.agent_definitions_db import AgentDefinition
        from app.stores.runtime_invocations_db import AgentRuntimeSession
        from app.stores.repository_catalog_db import RepositoryAttachment
        definitions = db.scalars(select(AgentDefinition).where(
            AgentDefinition.organization_id == scope.organization_id,
            AgentDefinition.project_id == scope.project_id).order_by(AgentDefinition.id).with_for_update()).all()
        runtimes = db.scalars(select(AgentRuntimeSession).where(
            AgentRuntimeSession.organization_id == scope.organization_id,
            AgentRuntimeSession.project_id == scope.project_id,
            AgentRuntimeSession.chat_session_id == scope.parent_chat_session_id)
            .order_by(AgentRuntimeSession.id).with_for_update()).all()
        recognized = set(snapshot.recognized_aliases)
        present = set()
        eligible: dict[str, set[str]] = {}
        for definition in definitions:
            recognized.update((definition.public_id, definition.name))
            if definition.lifecycle_state == "archived" or definition.definition_source == "project_r2":
                continue
            candidates = [row for row in runtimes if row.actor_id == definition.public_id
                          and row.status in {"launching", "online", "reconnecting"}]
            if len(candidates) != 1:
                continue
            row = candidates[0]
            if row.runtime_instance_name:
                recognized.add(row.runtime_instance_name)
            if ((row.project_session_id is None) != (row.selected_chat_session_id is None)
                    or row.selected_chat_session_id not in {None, scope.chat_session_id}
                    or row.project_session_id not in {None, uuid.UUID(current.project_session_id)}):
                continue
            attachment = db.get(RepositoryAttachment, row.repository_attachment_id, populate_existing=True)
            if (attachment is None or attachment.state != "active"
                    or attachment.organization_id != scope.organization_id
                    or attachment.project_id != scope.project_id
                    or attachment.chat_session_id != scope.parent_chat_session_id
                    or attachment.repository_id != row.repository_id):
                continue
            # A late heartbeat for the same actor's old runtime does not make
            # the new attachment available for an explicit @mention.
            if (definition.public_id in snapshot.online_actor_ids
                    and (snapshot.online_instances is None
                         or (definition.public_id, row.public_id) in snapshot.online_instances)):
                present.add(definition.public_id)
            for alias in (definition.public_id, definition.name, row.runtime_instance_name):
                if alias:
                    eligible.setdefault(alias.casefold(), set()).add(definition.public_id)
        frozen = HumanRoutingSnapshot(snapshot.default_mention, frozenset(recognized), frozenset(present))
        return definitions, eligible, frozen

    @classmethod
    def _human_recipients(cls, db, scope, current, router, snapshot, text):
        _, eligible, frozen = cls._routing_candidates(db, scope, current, snapshot)
        return router.plan_human_targets(text, snapshot=frozen,
            eligible_aliases={key: tuple(sorted(value)) for key, value in eligible.items()})

    def live_room_member(self, scope, auth_id):
        with self._sessions() as db:
            return live_member(db, scope, auth_id)

    def group_participants(self, *, scope: SubmissionScope, snapshot: HumanRoutingSnapshot):
        with self._sessions() as db:
            current, _ = self._submission_scope(db, scope)
            people = people_in_project(db, scope)
            definitions, eligible, checked = self._routing_candidates(db, scope, current, snapshot)
            agents = agent_participants(definitions, eligible, checked.online_actor_ids)
            return [item.model_dump(exclude_none=True) for item in people + agents]

    def commit_human_submission(self, *, scope: SubmissionScope, request: NormalizedSubmission,
                                queue_store, router, routing_snapshot: HumanRoutingSnapshot,
                                channels: tuple[str, ...]) -> CommittedSubmission:
        if queue_store.transaction_engine is not self._engine:
            raise SubmissionError("message.submission_unavailable", retryable=True)
        for attempt in range(2):
            try:
                return self._commit_human_once(scope, request, queue_store, router, routing_snapshot, channels)
            except IntegrityError as exc:
                if attempt:
                    raise SubmissionError("message.persistence_unavailable", retryable=True) from exc
        raise AssertionError("unreachable")

    def _commit_human_once(self, scope, normalized, queue, router, snapshot, channels):
        request = normalized.request
        with self._sessions() as db:
            current, user = self._submission_scope(db, scope, writing=True)
            previous = db.scalar(self._submission_query(scope, request.submission_id).with_for_update())
            if previous:
                if previous.payload_sha256 != normalized.payload_sha256:
                    raise SubmissionError("message.submission_conflict")
                return CommittedSubmission(self._receipt(previous, scope),
                    str(previous.source_message_db_id) if previous.source_message_db_id else None,
                    None, (), True)
            if request.channel not in channels:
                raise SubmissionError("message.channel_invalid")
            if classify_ordinary_input(request.text) == "command":
                raise SubmissionError("message.command_not_retryable")
            if request.reply_to is not None and self._message_row(db, scope.chat_session_id, request.reply_to) is None:
                raise SubmissionError("message.reply_not_found")
            targets = self._human_recipients(db, scope, current, router, snapshot, request.text)
            sequence = allocate_chat_message_sequence(db, scope.chat_session_id)
            receipt_id, message_id, ui_uid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            sender = person_label(user.display_name)
            timestamp = _now()
            metadata = {"sender": sender, "text": request.text, "type": request.msg_type,
                "channel": request.channel, "attachments": [], "uid": str(ui_uid),
                "timestamp": timestamp.timestamp(), "time": timestamp.strftime("%H:%M:%S"),
                "metadata": {"card": "plan", "kind": "plan", "is_plan": True} if request.msg_type == "plan" else {}}
            if request.reply_to is not None:
                metadata["reply_to"] = request.reply_to
            # Historical recipients are from this commit. Later roster changes
            # must never alter the delivery attribution for the saved message.
            metadata["queued_agent_ids"] = targets
            message = ChatMessage(id=message_id, chat_session_id=scope.chat_session_id,
                sequence=sequence, role="user", content=request.text, author_user_id=scope.user_id,
                metadata_json=json.dumps(metadata, ensure_ascii=False), created_at=timestamp)
            db.add(message)
            db.flush()
            projected = _project_message_row(message)
            from app.runtime.memory_delivery import original_room_source, delivery_memory_source
            source = original_room_source(projected, chat_id=str(scope.chat_session_id), sender_is_agent=False)
            payload = {"sender": sender, "text": f"{sender}: {request.text}",
                "channel": request.channel, "time": metadata["time"], "pdo_submission_v1": {
                    "receipt_id": str(receipt_id), "source_message_db_id": str(message_id),
                    "source_message_uid": str(ui_uid), "source_message_sequence": sequence}}
            validated_source = delivery_memory_source({"memory_source": source}, chat_id=str(scope.chat_session_id))
            if validated_source:
                payload["memory_source"] = validated_source
            entries = [{"agent_public_id": target, "delivery_id": str(delivery_id(receipt_id, target))} for target in targets]
            receipt = ChatSubmissionReceipt(id=receipt_id, organization_id=scope.organization_id,
                project_id=scope.project_id, parent_chat_session_id=scope.parent_chat_session_id,
                chat_session_id=scope.chat_session_id, author_user_id=scope.user_id,
                submission_id=uuid.UUID(request.submission_id), payload_sha256=normalized.payload_sha256,
                source_message_db_id=message_id, source_message_uid=ui_uid, source_message_sequence=sequence,
                channel=request.channel, deliveries=entries, committed_at=timestamp)
            db.add(receipt)
            rows = [queue.enqueue_in_transaction(db, delivery_id=uuid.UUID(item["delivery_id"]),
                organization_id=scope.organization_id, chat_session_id=scope.chat_session_id,
                agent_name=item["agent_public_id"], payload=payload, channel=request.channel) for item in entries]
            db.get(ChatSession, scope.chat_session_id).updated_at = timestamp
            db.flush()
            result = CommittedSubmission(self._receipt(receipt, scope), str(message_id),
                                         projected, tuple(queue._dict(row) for row in rows), False)
            try:
                db.commit()
            except IntegrityError:
                raise
            except SQLAlchemyError as exc:
                raise SubmissionCommitUnknown() from exc
            return result

    def on_message(self, callback: Callable[[dict], None]) -> None:
        self._callbacks.append(callback)

    def on_todo(self, callback: Callable[[str, int, str | None], None]) -> None:
        self._todo_callbacks.append(callback)

    def on_delete(self, callback: Callable[[list[int]], None]) -> None:
        self._delete_callbacks.append(callback)

    def on_transcript_change(self, callback: Callable[[str], None]) -> None:
        """Register a direct event for a committed non-add transcript mutation."""

        self._transcript_change_callbacks.append(callback)

    def _session_id(self, chat_session_id: str | uuid.UUID) -> uuid.UUID:
        return chat_session_id if isinstance(chat_session_id, uuid.UUID) else uuid.UUID(str(chat_session_id))

    def _next_sequence(self, session: Session, chat_session_id: uuid.UUID) -> int:
        return allocate_chat_message_sequence(session, chat_session_id)

    def _message_row(
        self,
        session: Session,
        chat_session_id: uuid.UUID,
        sequence: int,
    ) -> ChatMessage | None:
        return session.scalar(
            select(ChatMessage).where(
                ChatMessage.chat_session_id == chat_session_id,
                ChatMessage.sequence == sequence,
            )
        )

    def _fire_message(self, msg: dict) -> None:
        for cb in self._callbacks:
            try:
                cb(msg)
            except Exception:
                pass

    def _fire_todo(self, chat_session_id: str, msg_id: int, status: str | None) -> None:
        for cb in self._todo_callbacks:
            try:
                cb(chat_session_id, msg_id, status)
            except Exception:
                pass

    def _fire_delete(self, deleted: list[int]) -> None:
        for cb in self._delete_callbacks:
            try:
                cb(deleted)
            except Exception:
                pass

    def _fire_transcript_change(self, chat_session_id: uuid.UUID) -> None:
        for cb in self._transcript_change_callbacks:
            try:
                cb(str(chat_session_id))
            except Exception:
                pass

    def add(
        self,
        chat_session_id: str,
        sender: str,
        text: str,
        msg_type: str = "chat",
        attachments: list | None = None,
        reply_to: int | None = None,
        channel: str = "general",
        metadata: dict | None = None,
        uid: str | None = None,
        timestamp: float | None = None,
        time_str: str | None = None,
        author_user_id: str | uuid.UUID | None = None,
        author_actor_id: str | None = None,
        _bulk: bool = False,
    ) -> dict:
        cs_id = self._session_id(chat_session_id)
        ts = timestamp if timestamp is not None else time.time()
        meta_payload: dict[str, Any] = {
            "sender": sender,
            "text": text,
            "type": msg_type,
            "channel": channel,
            "attachments": attachments or [],
            "uid": uid or str(uuid.uuid4()),
            "timestamp": ts,
            "time": time_str or time.strftime("%H:%M:%S"),
            "metadata": metadata or {},
            "deleted": False,
        }
        if reply_to is not None:
            meta_payload["reply_to"] = reply_to

        if author_actor_id:
            meta_payload["author_actor_id"] = author_actor_id
        role = "agent" if author_actor_id else _normalize_role(sender, msg_type, agent_names=self._agent_names)
        author_uuid = None
        if author_user_id is not None:
            author_uuid = (
                author_user_id
                if isinstance(author_user_id, uuid.UUID)
                else uuid.UUID(str(author_user_id))
            )
            if role != "system":
                role = "user"

        with self._lock, self._sessions() as session:
            sequence = self._next_sequence(session, cs_id)
            row = ChatMessage(
                chat_session_id=cs_id,
                sequence=sequence,
                role=role,
                content=text,
                author_user_id=author_uuid,
                metadata_json=json.dumps(meta_payload, ensure_ascii=False),
            )
            session.add(row)
            chat_session = session.get(ChatSession, cs_id)
            if chat_session is not None:
                chat_session.updated_at = _now()
            session.commit()
            projected = _project_message_row(row)

        if not _bulk:
            self._fire_message(projected)
        return projected

    def get_by_sequence(self, chat_session_id: str, sequence: int) -> dict | None:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            row = self._message_row(session, cs_id, sequence)
            return _project_message_row(row) if row else None

    def get_by_id(self, chat_session_id: str, sequence: int) -> dict | None:
        return self.get_by_sequence(chat_session_id, sequence)

    def get_recent(
        self,
        chat_session_id: str,
        count: int = 50,
        channel: str | None = None,
    ) -> list[dict]:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(ChatMessage)
                .where(ChatMessage.chat_session_id == cs_id)
                .order_by(ChatMessage.sequence.desc())
            ).all()
        projected = [_project_message_row(row) for row in reversed(rows)]
        if channel:
            projected = [m for m in projected if m.get("channel", "general") == channel]
        if count <= 0:
            return []
        return projected[-count:]

    def get_recent_by_channels(
        self,
        chat_session_id: str,
        count: int,
        channels: list[str],
    ) -> list[dict]:
        channel_names = list(dict.fromkeys(channels))
        if count <= 0 or not channel_names:
            return []
        per_channel: dict[str, list[dict]] = {name: [] for name in channel_names}
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(ChatMessage)
                .where(ChatMessage.chat_session_id == cs_id)
                .order_by(ChatMessage.sequence.desc())
            ).all()
        for row in rows:
            projected = _project_message_row(row)
            channel = projected.get("channel", "general")
            bucket = per_channel.get(channel)
            if bucket is None or len(bucket) >= count:
                continue
            bucket.append(projected)
        out: list[dict] = []
        for bucket in per_channel.values():
            out.extend(bucket)
        out.sort(key=lambda m: m.get("timestamp", 0))
        return out

    def get_since(
        self,
        chat_session_id: str,
        since_id: int = 0,
        channel: str | None = None,
    ) -> list[dict]:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(ChatMessage)
                .where(
                    ChatMessage.chat_session_id == cs_id,
                    ChatMessage.sequence > since_id,
                )
                .order_by(ChatMessage.sequence.asc())
            ).all()
        projected = [_project_message_row(row) for row in rows]
        if channel:
            projected = [m for m in projected if m.get("channel", "general") == channel]
        return projected

    def list_messages(self, chat_session_id: str, limit: int | None = None) -> list[dict]:
        cs_id = self._session_id(chat_session_id)
        stmt = (
            select(ChatMessage)
            .where(ChatMessage.chat_session_id == cs_id)
            .order_by(ChatMessage.sequence.asc())
        )
        if limit is not None and limit > 0:
            stmt = stmt.limit(limit)
        with self._lock, self._sessions() as session:
            rows = session.scalars(stmt).all()
        return [_project_message_row(row) for row in rows]

    def delete(self, chat_session_id: str, sequences: list[int]) -> list[int]:
        cs_id = self._session_id(chat_session_id)
        deleted: list[int] = []
        with self._lock, self._sessions() as session:
            session.scalar(select(ChatSession).where(ChatSession.id == cs_id).with_for_update())
            for sequence in sequences:
                row = self._message_row(session, cs_id, sequence)
                if row is None:
                    continue
                pin = session.scalar(
                    select(ChatMessagePin).where(
                        ChatMessagePin.chat_session_id == cs_id,
                        ChatMessagePin.message_sequence == sequence,
                    )
                )
                if pin is not None:
                    session.delete(pin)
                session.delete(row)
                deleted.append(sequence)
            session.commit()
        if deleted:
            self._fire_delete(deleted)
            self._fire_transcript_change(cs_id)
        return deleted

    def update_message(
        self,
        chat_session_id: str,
        sequence: int,
        updates: dict,
    ) -> dict | None:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            row = self._message_row(session, cs_id, sequence)
            if row is None:
                return None
            meta = _parse_metadata(row.metadata_json)
            for key, value in updates.items():
                if key in {
                    "sender",
                    "text",
                    "type",
                    "channel",
                    "attachments",
                    "reply_to",
                    "uid",
                    "timestamp",
                    "time",
                    "deleted",
                }:
                    meta[key] = value
                elif key == "metadata" and isinstance(value, dict):
                    meta["metadata"] = value
                else:
                    nested = meta.setdefault("metadata", {})
                    if isinstance(nested, dict):
                        nested[key] = value
            if "text" in updates:
                row.content = str(updates["text"])
            row.metadata_json = json.dumps(meta, ensure_ascii=False)
            session.commit()
            projected = _project_message_row(row)
        self._fire_transcript_change(cs_id)
        return projected

    def update_message_atomic(
        self,
        chat_session_id: str,
        sequence: int,
        mutator: Callable[[dict], dict | None],
        expected_type: str | None = None,
    ) -> dict | None:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            row = session.scalar(
                select(ChatMessage)
                .where(
                    ChatMessage.chat_session_id == cs_id,
                    ChatMessage.sequence == sequence,
                )
                .with_for_update()
            )
            if row is None:
                return None
            projected = _project_message_row(row)
            if expected_type is not None and projected.get("type") != expected_type:
                return None
            updates = mutator(projected)
            if not updates:
                return None
            meta = _parse_metadata(row.metadata_json)
            for key, value in updates.items():
                if key in {
                    "sender",
                    "text",
                    "type",
                    "channel",
                    "attachments",
                    "reply_to",
                    "uid",
                    "timestamp",
                    "time",
                    "deleted",
                }:
                    meta[key] = value
                elif key == "metadata" and isinstance(value, dict):
                    meta["metadata"] = value
                else:
                    nested = meta.setdefault("metadata", {})
                    if isinstance(nested, dict):
                        nested[key] = value
            if "text" in updates:
                row.content = str(updates["text"])
            row.metadata_json = json.dumps(meta, ensure_ascii=False)
            session.commit()
            projected = _project_message_row(row)
        self._fire_transcript_change(cs_id)
        return projected

    def update_reply_to(
        self,
        chat_session_id: str,
        sequence: int,
        reply_sequence: int,
    ) -> None:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            row = self._message_row(session, cs_id, sequence)
            if row is None:
                return
            meta = _parse_metadata(row.metadata_json)
            meta["reply_to"] = reply_sequence
            row.metadata_json = json.dumps(meta, ensure_ascii=False)
            session.commit()
        self._fire_transcript_change(cs_id)

    def clear(self, chat_session_id: str, channel: str | None = None) -> None:
        cs_id = self._session_id(chat_session_id)
        to_delete: list[int] = []
        with self._lock, self._sessions() as session:
            session.scalar(select(ChatSession).where(ChatSession.id == cs_id).with_for_update())
            rows = session.scalars(
                select(ChatMessage).where(ChatMessage.chat_session_id == cs_id)
            ).all()
            for row in rows:
                projected = _project_message_row(row)
                if channel and projected.get("channel", "general") != channel:
                    continue
                pin = session.scalar(
                    select(ChatMessagePin).where(
                        ChatMessagePin.chat_session_id == cs_id,
                        ChatMessagePin.message_sequence == row.sequence,
                    )
                )
                if pin is not None:
                    session.delete(pin)
                session.delete(row)
                to_delete.append(row.sequence)
            session.commit()
        if to_delete:
            self._fire_delete(to_delete)
            self._fire_transcript_change(cs_id)

    def rename_channel(self, chat_session_id: str, old_name: str, new_name: str) -> None:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(ChatMessage).where(ChatMessage.chat_session_id == cs_id)
            ).all()
            changed = False
            for row in rows:
                meta = _parse_metadata(row.metadata_json)
                if meta.get("channel") == old_name:
                    meta["channel"] = new_name
                    row.metadata_json = json.dumps(meta, ensure_ascii=False)
                    changed = True
            if changed:
                session.commit()
        if changed:
            self._fire_transcript_change(cs_id)

    def rename_sender(self, chat_session_id: str, old_name: str, new_name: str) -> int:
        cs_id = self._session_id(chat_session_id)
        count = 0
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(ChatMessage).where(ChatMessage.chat_session_id == cs_id)
            ).all()
            for row in rows:
                meta = _parse_metadata(row.metadata_json)
                if meta.get("sender") == old_name:
                    meta["sender"] = new_name
                    row.metadata_json = json.dumps(meta, ensure_ascii=False)
                    count += 1
            if count:
                session.commit()
        if count:
            self._fire_transcript_change(cs_id)
        return count

    def delete_channel(self, chat_session_id: str, name: str) -> None:
        self.clear(chat_session_id, channel=name)

    def _pin_row(
        self,
        session: Session,
        chat_session_id: uuid.UUID,
        sequence: int,
    ) -> ChatMessagePin | None:
        return session.scalar(
            select(ChatMessagePin).where(
                ChatMessagePin.chat_session_id == chat_session_id,
                ChatMessagePin.message_sequence == sequence,
            )
        )

    def add_todo(self, chat_session_id: str, sequence: int) -> bool:
        return self.add_pin(chat_session_id, sequence)

    def add_pin(self, chat_session_id: str, sequence: int) -> bool:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            if self._message_row(session, cs_id, sequence) is None:
                return False
            existing = self._pin_row(session, cs_id, sequence)
            if existing is None:
                session.add(
                    ChatMessagePin(
                        chat_session_id=cs_id,
                        message_sequence=sequence,
                        status="todo",
                    )
                )
            else:
                existing.status = "todo"
                existing.updated_at = _now()
            session.commit()
        self._fire_todo(str(cs_id), sequence, "todo")
        return True

    def complete_todo(self, chat_session_id: str, sequence: int) -> bool:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            pin = self._pin_row(session, cs_id, sequence)
            if pin is None:
                return False
            pin.status = "done"
            pin.updated_at = _now()
            session.commit()
        self._fire_todo(str(cs_id), sequence, "done")
        return True

    def reopen_todo(self, chat_session_id: str, sequence: int) -> bool:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            pin = self._pin_row(session, cs_id, sequence)
            if pin is None:
                return False
            pin.status = "todo"
            pin.updated_at = _now()
            session.commit()
        self._fire_todo(str(cs_id), sequence, "todo")
        return True

    def remove_todo(self, chat_session_id: str, sequence: int) -> bool:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            pin = self._pin_row(session, cs_id, sequence)
            if pin is None:
                return False
            session.delete(pin)
            session.commit()
        self._fire_todo(str(cs_id), sequence, None)
        return True

    def get_todo_status(self, chat_session_id: str, sequence: int) -> str | None:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            pin = self._pin_row(session, cs_id, sequence)
            return pin.status if pin else None

    def get_todos(self, chat_session_id: str) -> dict[int, str]:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            pins = session.scalars(
                select(ChatMessagePin).where(ChatMessagePin.chat_session_id == cs_id)
            ).all()
        return {pin.message_sequence: pin.status for pin in pins}

    def get_todo_messages(
        self,
        chat_session_id: str,
        status: str | None = None,
    ) -> list[dict]:
        cs_id = self._session_id(chat_session_id)
        with self._lock, self._sessions() as session:
            stmt = select(ChatMessagePin).where(ChatMessagePin.chat_session_id == cs_id)
            if status:
                stmt = stmt.where(ChatMessagePin.status == status)
            pins = session.scalars(stmt.order_by(ChatMessagePin.message_sequence.asc())).all()
            out: list[dict] = []
            for pin in pins:
                row = self._message_row(session, cs_id, pin.message_sequence)
                if row is not None:
                    out.append(_project_message_row(row))
            return out

    def bulk_import_messages(
        self,
        chat_session_id: str,
        rows: list[dict],
    ) -> list[dict]:
        created: list[dict] = []
        for row in rows:
            created.append(
                self.add(
                    chat_session_id,
                    row.get("sender", "system"),
                    row.get("text", ""),
                    msg_type=row.get("type", "chat"),
                    attachments=row.get("attachments"),
                    reply_to=row.get("reply_to"),
                    channel=row.get("channel", "general"),
                    metadata=row.get("metadata"),
                    uid=row.get("uid"),
                    timestamp=row.get("timestamp"),
                    time_str=row.get("time"),
                    _bulk=True,
                )
            )
        if created:
            self._fire_transcript_change(self._session_id(chat_session_id))
        return created
