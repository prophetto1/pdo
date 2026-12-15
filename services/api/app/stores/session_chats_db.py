"""PostgreSQL authority for project sessions and their child chats."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import secrets
import threading
from typing import Any, Callable
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.runtime.chat_scope import RuntimeChatScopeError, RuntimeRoomScope
from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base
from app.stores.identity_db import ChatSession


MAX_OPEN_SESSION_CHATS = 4
MAX_SESSION_CHAT_CATALOG = 64


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _new_chat_hash() -> str:
    return f"chat_{secrets.token_urlsafe(18)}"


def _main_chat_hash(chat_session_id: uuid.UUID) -> str:
    return f"chat_{chat_session_id.hex}"


def main_chat_hash(chat_session_id: str | uuid.UUID) -> str:
    """Return the stable public child-chat ID for a parent's initial chat."""

    return _main_chat_hash(_uuid(chat_session_id))


class SessionChatError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class ProjectSession(Base):
    __tablename__ = "project_sessions"
    __table_args__ = (
        UniqueConstraint("id", "organization_id", "project_id", name="uq_project_sessions_full_scope"),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            ondelete="CASCADE",
            name="fk_project_sessions_project_scope",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "session_hash",
            name="uq_project_sessions_scope_hash",
        ),
        Index(
            "ix_project_sessions_project_updated",
            "organization_id",
            "project_id",
            "updated_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    session_hash: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now
    )
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ProjectSessionChat(Base):
    __tablename__ = "project_session_chats"
    __table_args__ = (
        UniqueConstraint("project_session_id", "chat_session_id", name="uq_project_session_chats_parent_child"),
        UniqueConstraint(
            "project_session_id",
            "position",
            name="uq_project_session_chats_position",
        ),
        UniqueConstraint(
            "project_session_id",
            "chat_hash",
            name="uq_project_session_chats_hash",
        ),
        CheckConstraint("position >= 0", name="ck_project_session_chats_position"),
        Index(
            "uq_project_session_chats_main",
            "project_session_id",
            unique=True,
            postgresql_where=text("is_main"),
        ),
        Index(
            "ix_project_session_chats_open",
            "project_session_id",
            "is_open",
            "position",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    project_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("project_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    chat_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    chat_hash: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    is_main: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now, onupdate=_now
    )


@dataclass(frozen=True)
class _LockedRuntimeChatScope:
    parent: ChatSession
    selected: ChatSession
    catalog: ProjectSession | None
    parent_membership: ProjectSessionChat | None
    selected_membership: ProjectSessionChat | None


def _scoped_chat(db, chat_id, organization_id, project_id, *, lock=False):
    query = select(ChatSession).where(
        ChatSession.id == _uuid(chat_id),
        ChatSession.organization_id == _uuid(organization_id),
        ChatSession.project_id == _uuid(project_id),
    ).execution_options(populate_existing=True)
    return db.scalar(query.with_for_update() if lock else query)


def lock_runtime_chat_scope(
    db, *, organization_id, project_id, parent_chat_session_id, selected_chat_session_id,
) -> _LockedRuntimeChatScope | None:
    """One lock order for runtime creation and chat close/archive.

    Discovery is not authority. Re-read every relationship after parent and
    selected locks, with fresh ORM values even if discovery loaded the rows.
    """
    parent = _scoped_chat(db, parent_chat_session_id, organization_id, project_id, lock=True)
    if parent is None:
        return None
    selected = parent if _uuid(selected_chat_session_id) == parent.id else _scoped_chat(
        db, selected_chat_session_id, organization_id, project_id, lock=True,
    )
    if selected is None:
        return None
    discovered = db.scalar(select(ProjectSessionChat).where(
        ProjectSessionChat.chat_session_id == parent.id,
    ).execution_options(populate_existing=True))
    if discovered is None:
        if selected.id != parent.id:
            raise RuntimeChatScopeError()
        return _LockedRuntimeChatScope(parent, selected, None, None, None)
    # A newly adopted child cannot become its own attachment parent. Refuse
    # before waiting for its real parent/catalog in an inverted lock order.
    if not discovered.is_main:
        raise RuntimeChatScopeError()
    catalog = db.scalar(select(ProjectSession).where(
        ProjectSession.id == discovered.project_session_id,
        ProjectSession.organization_id == _uuid(organization_id),
        ProjectSession.project_id == _uuid(project_id),
    ).with_for_update().execution_options(populate_existing=True))
    if catalog is None or catalog.session_hash != parent.session_hash:
        raise RuntimeChatScopeError()
    parent_member = db.scalar(select(ProjectSessionChat).where(
        ProjectSessionChat.project_session_id == catalog.id,
        ProjectSessionChat.chat_session_id == parent.id,
    ).with_for_update().execution_options(populate_existing=True))
    selected_member = parent_member if selected.id == parent.id else db.scalar(
        select(ProjectSessionChat).where(
            ProjectSessionChat.project_session_id == catalog.id,
            ProjectSessionChat.chat_session_id == selected.id,
        ).with_for_update().execution_options(populate_existing=True)
    )
    if parent_member is None or not parent_member.is_main or selected_member is None:
        raise RuntimeChatScopeError()
    return _LockedRuntimeChatScope(parent, selected, catalog, parent_member, selected_member)


def runtime_scope_from_locked(locked, *, require_open=True) -> RuntimeRoomScope | None:
    """Validate current state; also used by the read-only discovery path."""
    if locked is None:
        return None
    parent, selected, catalog = locked.parent, locked.selected, locked.catalog
    if parent.status != "active" or selected.status != "active":
        return None
    if require_open and (parent.archived_at is not None or selected.archived_at is not None):
        return None
    if catalog is None:
        return RuntimeRoomScope(str(parent.id), None, str(parent.id), parent.session_hash, None, None)
    main, member = locked.parent_membership, locked.selected_membership
    if (main is None or not main.is_main or member is None
            or catalog.session_hash != parent.session_hash
            or catalog.organization_id != parent.organization_id
            or catalog.project_id != parent.project_id
            or selected.organization_id != parent.organization_id
            or selected.project_id != parent.project_id):
        raise RuntimeChatScopeError()
    if catalog.status != "active" or (require_open and (catalog.archived_at is not None or not member.is_open)):
        return None
    return RuntimeRoomScope(str(parent.id), str(catalog.id), str(selected.id), catalog.session_hash, member.chat_hash, bool(member.is_main))


def assert_no_active_runtime(db, *, organization_id, project_id, chat_session_id) -> None:
    """Caller must hold the chat's common-order lock before this predicate."""
    from app.stores.runtime_invocations_db import ACTIVE_STATUSES, AgentRuntimeSession

    active = db.scalar(select(AgentRuntimeSession.id).where(
        AgentRuntimeSession.organization_id == _uuid(organization_id),
        AgentRuntimeSession.project_id == _uuid(project_id),
        AgentRuntimeSession.status.in_(ACTIVE_STATUSES),
        ((AgentRuntimeSession.chat_session_id == _uuid(chat_session_id))
         | (AgentRuntimeSession.selected_chat_session_id == _uuid(chat_session_id))),
    ).limit(1))
    if active is not None:
        raise SessionChatError("chat.runtime_active", "Stop the active runtime before closing or archiving this chat.")


def _lock_metadata_chat(db, *, organization_id, project_id, session_hash):
    """Discover parent first; retry a concurrent standalone adoption once."""
    for attempt in range(2):
        chat = db.scalar(select(ChatSession).where(
            ChatSession.organization_id == _uuid(organization_id),
            ChatSession.project_id == _uuid(project_id),
            ChatSession.session_hash == session_hash,
            ChatSession.status == "active",
        ).execution_options(populate_existing=True))
        if chat is None:
            return None
        membership = db.scalar(select(ProjectSessionChat).where(ProjectSessionChat.chat_session_id == chat.id).execution_options(populate_existing=True))
        catalog_id = membership.project_session_id if membership else None
        parent_id = db.scalar(select(ProjectSessionChat.chat_session_id).where(
            ProjectSessionChat.project_session_id == catalog_id,
            ProjectSessionChat.is_main.is_(True),
        )) if catalog_id else chat.id
        if parent_id is None:
            raise RuntimeChatScopeError()
        try:
            locked = lock_runtime_chat_scope(db, organization_id=organization_id, project_id=project_id,
                parent_chat_session_id=parent_id, selected_chat_session_id=chat.id)
            if locked is not None and (locked.catalog.id if locked.catalog else None) == catalog_id:
                return locked
        except RuntimeChatScopeError:
            if attempt:
                raise
        db.rollback()
    raise RuntimeChatScopeError()


class SqlAlchemySessionChatStore:
    def __init__(self, database_url: str | Engine) -> None:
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

    def read_runtime_chat_scope(
        self, *, organization_id, project_id, parent_chat_session_id,
        chat_hash: str | None, require_open: bool = True,
    ) -> RuntimeRoomScope | None:
        """SELECT-only lookup: never adopt a legacy chat or reconcile bundles."""
        with self._sessions() as db:
            parent = _scoped_chat(db, parent_chat_session_id, organization_id, project_id)
            if parent is None:
                return None
            main = db.scalar(select(ProjectSessionChat).where(ProjectSessionChat.chat_session_id == parent.id))
            if main is None:
                if chat_hash is not None:
                    return None
                return runtime_scope_from_locked(_LockedRuntimeChatScope(parent, parent, None, None, None), require_open=require_open)
            if not main.is_main:
                raise RuntimeChatScopeError()
            catalog = db.get(ProjectSession, main.project_session_id)
            member = main if chat_hash is None else db.scalar(select(ProjectSessionChat).where(
                ProjectSessionChat.project_session_id == main.project_session_id,
                ProjectSessionChat.chat_hash == chat_hash,
            ))
            if member is None or catalog is None:
                return None
            selected = _scoped_chat(db, member.chat_session_id, organization_id, project_id)
            if selected is None:
                return None
            return runtime_scope_from_locked(_LockedRuntimeChatScope(parent, selected, catalog, main, member), require_open=require_open)

    def read_persisted_runtime_scope(self, runtime: dict[str, Any]) -> RuntimeRoomScope | None:
        from app.runtime.chat_scope import delivery_chat_session_id

        selected_id = delivery_chat_session_id(runtime)
        catalog_id = runtime.get("project_session_id")
        chat_hash = None
        if catalog_id is not None:
            with self._sessions() as db:
                chat_hash = db.scalar(select(ProjectSessionChat.chat_hash).where(
                    ProjectSessionChat.project_session_id == _uuid(catalog_id),
                    ProjectSessionChat.chat_session_id == _uuid(selected_id),
                ))
            if chat_hash is None:
                raise RuntimeChatScopeError()
        resolved = self.read_runtime_chat_scope(
            organization_id=runtime["organization_id"], project_id=runtime["project_id"],
            parent_chat_session_id=runtime["chat_session_id"], chat_hash=chat_hash, require_open=False,
        )
        if resolved is not None and (resolved.delivery_chat_session_id != selected_id
                or (catalog_id is not None and resolved.project_session_id != str(catalog_id))):
            raise RuntimeChatScopeError()
        return resolved

    def ensure_project_session(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        session_hash: str,
    ) -> dict[str, Any] | None:
        organization_uuid = _uuid(organization_id)
        project_uuid = _uuid(project_id)
        normalized_hash = str(session_hash or "").strip()
        if not normalized_hash:
            return None

        with self._lock, self._sessions() as db:
            parent = db.scalar(
                select(ProjectSession).where(
                    ProjectSession.organization_id == organization_uuid,
                    ProjectSession.project_id == project_uuid,
                    ProjectSession.session_hash == normalized_hash,
                    ProjectSession.status == "active",
                )
            )
            if parent is not None:
                return self._project_session_summary(parent)

            main = db.scalar(
                select(ChatSession)
                .where(
                    ChatSession.organization_id == organization_uuid,
                    ChatSession.project_id == project_uuid,
                    ChatSession.session_hash == normalized_hash,
                    ChatSession.status == "active",
                    ChatSession.archived_at.is_(None),
                )
                .with_for_update()
            )
            if main is None:
                return None
            existing_membership = db.scalar(
                select(ProjectSessionChat.id).where(
                    ProjectSessionChat.chat_session_id == main.id
                )
            )
            if existing_membership is not None:
                # A child ChatSession already belongs to another parent and
                # must never be lazily adopted as a second project session.
                return None
            if not str(main.title or "").strip():
                main.title = "New Conversation"

            # Parent session and main membership each mint their own UUID.
            # Only chat_session_id points at the message-room ChatSession.
            parent = ProjectSession(
                session_hash=normalized_hash,
                organization_id=organization_uuid,
                project_id=project_uuid,
                created_by_user_id=main.created_by_user_id,
                status="active",
                created_at=main.created_at,
                updated_at=main.updated_at,
            )
            db.add(parent)
            db.flush()
            db.add(
                ProjectSessionChat(
                    project_session_id=parent.id,
                    chat_session_id=main.id,
                    chat_hash=_main_chat_hash(main.id),
                    position=0,
                    is_main=True,
                    is_open=True,
                    created_at=main.created_at,
                    updated_at=main.updated_at,
                )
            )
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                parent = db.scalar(
                    select(ProjectSession).where(
                        ProjectSession.organization_id == organization_uuid,
                        ProjectSession.project_id == project_uuid,
                        ProjectSession.session_hash == normalized_hash,
                        ProjectSession.status == "active",
                    )
                )
                if parent is None:
                    raise
            return self._project_session_summary(parent)

    def list_chats(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        session_hash: str,
    ) -> dict[str, Any] | None:
        parent = self.ensure_project_session(
            organization_id=organization_id,
            project_id=project_id,
            session_hash=session_hash,
        )
        if parent is None:
            return None
        with self._lock, self._sessions() as db:
            parent_row = db.get(ProjectSession, _uuid(parent["id"]))
            return self._catalog_summary(db, parent_row) if parent_row is not None else None

    def create_chat(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        session_hash: str,
        created_by_user_id: str | uuid.UUID,
        title: str = "New Chat",
        before_commit: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        parent = self.ensure_project_session(
            organization_id=organization_id,
            project_id=project_id,
            session_hash=session_hash,
        )
        if parent is None:
            raise SessionChatError("session_not_found", "Project session was not found.")
        normalized_title = str(title or "").strip() or "New Chat"
        if len(normalized_title) > 240:
            raise SessionChatError("invalid_title", "Chat titles cannot exceed 240 characters.")

        with self._lock, self._sessions() as db:
            parent_row = db.scalar(
                select(ProjectSession)
                .where(ProjectSession.id == _uuid(parent["id"]))
                .with_for_update()
            )
            if parent_row is None or parent_row.status != "active":
                raise SessionChatError("session_not_found", "Project session was not found.")
            open_count = db.scalar(
                select(func.count(ProjectSessionChat.id))
                .join(ChatSession, ChatSession.id == ProjectSessionChat.chat_session_id)
                .where(
                    ProjectSessionChat.project_session_id == parent_row.id,
                    ProjectSessionChat.is_open.is_(True),
                    ChatSession.status == "active",
                    ChatSession.archived_at.is_(None),
                )
            ) or 0
            if open_count >= MAX_OPEN_SESSION_CHATS:
                raise SessionChatError(
                    "open_chat_limit",
                    f"A project session can have at most {MAX_OPEN_SESSION_CHATS} open chats.",
                )
            catalog_count = db.scalar(
                select(func.count(ProjectSessionChat.id)).where(
                    ProjectSessionChat.project_session_id == parent_row.id
                )
            ) or 0
            if catalog_count >= MAX_SESSION_CHAT_CATALOG:
                raise SessionChatError(
                    "chat_catalog_limit",
                    (
                        "A project session can retain at most "
                        f"{MAX_SESSION_CHAT_CATALOG} chats. Start a new session "
                        "before creating another chat."
                    ),
                )
            next_position = db.scalar(
                select(func.max(ProjectSessionChat.position)).where(
                    ProjectSessionChat.project_session_id == parent_row.id
                )
            )
            chat_hash = _new_chat_hash()
            chat = ChatSession(
                session_hash=chat_hash,
                organization_id=parent_row.organization_id,
                project_id=parent_row.project_id,
                created_by_user_id=_uuid(created_by_user_id),
                title=normalized_title,
                mode="scratch",
                status="active",
            )
            db.add(chat)
            db.flush()
            membership = ProjectSessionChat(
                project_session_id=parent_row.id,
                chat_session_id=chat.id,
                chat_hash=chat_hash,
                position=int(next_position if next_position is not None else -1) + 1,
                is_main=False,
                is_open=True,
            )
            db.add(membership)
            parent_row.updated_at = _now()
            db.flush()
            if before_commit is not None:
                before_commit(self._bundle_catalog_summary(db, parent_row))
            db.commit()
            return self._chat_summary(parent_row.session_hash, membership, chat)

    def update_chat(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        session_hash: str,
        chat_hash: str,
        title: str | None = None,
        is_open: bool | None = None,
        before_commit: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any] | None:
        parent = self.ensure_project_session(
            organization_id=organization_id,
            project_id=project_id,
            session_hash=session_hash,
        )
        if parent is None:
            return None
        normalized_chat_hash = str(chat_hash or "").strip()
        with self._lock, self._sessions() as db:
            selected_id = db.scalar(select(ProjectSessionChat.chat_session_id).where(
                ProjectSessionChat.project_session_id == _uuid(parent["id"]),
                ProjectSessionChat.chat_hash == normalized_chat_hash,
            ))
            parent_id = db.scalar(select(ProjectSessionChat.chat_session_id).where(
                ProjectSessionChat.project_session_id == _uuid(parent["id"]),
                ProjectSessionChat.is_main.is_(True),
            ))
            if selected_id is None or parent_id is None:
                return None
            locked = lock_runtime_chat_scope(db, organization_id=organization_id, project_id=project_id,
                parent_chat_session_id=parent_id, selected_chat_session_id=selected_id)
            if locked is None or runtime_scope_from_locked(locked, require_open=False) is None:
                return None
            chat, parent_row, membership = locked.selected, locked.catalog, locked.selected_membership
            if parent_row is None or membership is None or str(parent_row.id) != parent["id"] or membership.chat_hash != normalized_chat_hash or chat.archived_at is not None:
                return None
            if is_open is False:
                assert_no_active_runtime(db, organization_id=organization_id, project_id=project_id, chat_session_id=chat.id)

            if title is not None:
                normalized_title = str(title).strip()
                if not normalized_title:
                    raise SessionChatError("invalid_title", "Chat title is required.")
                if len(normalized_title) > 240:
                    raise SessionChatError(
                        "invalid_title", "Chat titles cannot exceed 240 characters."
                    )
                chat.title = normalized_title

            if is_open is not None and is_open != membership.is_open:
                open_count = db.scalar(
                    select(func.count(ProjectSessionChat.id))
                    .join(ChatSession, ChatSession.id == ProjectSessionChat.chat_session_id)
                    .where(
                        ProjectSessionChat.project_session_id == parent_row.id,
                        ProjectSessionChat.is_open.is_(True),
                        ChatSession.status == "active",
                        ChatSession.archived_at.is_(None),
                    )
                ) or 0
                if not is_open and open_count <= 1:
                    raise SessionChatError(
                        "last_open_chat_required",
                        "A project session must keep at least one chat open.",
                    )
                if is_open:
                    if open_count >= MAX_OPEN_SESSION_CHATS:
                        raise SessionChatError(
                            "open_chat_limit",
                            f"A project session can have at most {MAX_OPEN_SESSION_CHATS} open chats.",
                        )
                membership.is_open = is_open
                membership.updated_at = _now()

            parent_row.updated_at = _now()
            if before_commit is not None:
                before_commit(self._bundle_catalog_summary(db, parent_row))
            db.commit()
            return self._chat_summary(parent_row.session_hash, membership, chat)

    def reorder_open_chats(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        session_hash: str,
        chat_hashes: list[str],
        before_commit: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any] | None:
        parent = self.ensure_project_session(
            organization_id=organization_id,
            project_id=project_id,
            session_hash=session_hash,
        )
        if parent is None:
            return None

        normalized_hashes = [str(chat_hash or "").strip() for chat_hash in chat_hashes]
        if (
            not normalized_hashes
            or any(not chat_hash for chat_hash in normalized_hashes)
            or len(set(normalized_hashes)) != len(normalized_hashes)
            or len(normalized_hashes) > MAX_OPEN_SESSION_CHATS
        ):
            raise SessionChatError(
                "invalid_chat_order",
                "Chat order must contain unique non-empty chat IDs.",
            )

        with self._lock, self._sessions() as db:
            parent_row = db.scalar(
                select(ProjectSession)
                .where(ProjectSession.id == _uuid(parent["id"]))
                .with_for_update()
            )
            if parent_row is None or parent_row.status != "active":
                return None

            open_memberships = list(db.scalars(
                select(ProjectSessionChat)
                .join(ChatSession, ChatSession.id == ProjectSessionChat.chat_session_id)
                .where(
                    ProjectSessionChat.project_session_id == parent_row.id,
                    ProjectSessionChat.is_open.is_(True),
                    ChatSession.status == "active",
                    ChatSession.archived_at.is_(None),
                )
                .order_by(ProjectSessionChat.position.asc())
                .with_for_update(of=ProjectSessionChat)
            ).all())
            open_by_hash = {
                membership.chat_hash: membership for membership in open_memberships
            }
            if set(normalized_hashes) != set(open_by_hash):
                raise SessionChatError(
                    "invalid_chat_order",
                    "Chat order must contain every currently open chat exactly once.",
                )

            ordered_slots = sorted(membership.position for membership in open_memberships)
            highest_position = db.scalar(
                select(func.max(ProjectSessionChat.position)).where(
                    ProjectSessionChat.project_session_id == parent_row.id
                )
            )
            highest_position = int(highest_position) if highest_position is not None else -1
            # Move open memberships into collision-free temporary slots before
            # assigning the requested order to their existing visible slots.
            for offset, membership in enumerate(open_memberships, start=1):
                membership.position = highest_position + offset
            db.flush()
            for slot, chat_hash in zip(ordered_slots, normalized_hashes, strict=True):
                membership = open_by_hash[chat_hash]
                membership.position = slot
                membership.updated_at = _now()

            parent_row.updated_at = _now()
            if before_commit is not None:
                before_commit(self._bundle_catalog_summary(db, parent_row))
            db.commit()

        return self.list_chats(
            organization_id=organization_id,
            project_id=project_id,
            session_hash=session_hash,
        )

    def update_chat_session_metadata(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        chat_session_hash: str,
        title: str | None = None,
        archived: bool | None = None,
    ) -> dict[str, Any] | None:
        """Update standalone or session-owned metadata under one chat lock.

        The legacy conversation endpoint also addresses child ``ChatSession``
        rows by their session hash. Locking the chat before classifying its
        ownership serializes first-session adoption with archive/restore. Once
        a chat belongs to a project session, the parent lock then applies the
        same open-tab invariants as the nested session-chat API.
        """

        organization_uuid = _uuid(organization_id)
        project_uuid = _uuid(project_id)
        normalized_hash = str(chat_session_hash or "").strip()
        if not normalized_hash:
            return None
        normalized_title = str(title).strip() if title is not None else None
        if title is not None and not normalized_title:
            raise SessionChatError("invalid_title", "Chat title is required.")
        if normalized_title is not None and len(normalized_title) > 240:
            raise SessionChatError(
                "invalid_title", "Chat titles cannot exceed 240 characters."
            )

        with self._lock, self._sessions() as db:
            locked = _lock_metadata_chat(db, organization_id=organization_uuid,
                project_id=project_uuid, session_hash=normalized_hash)
            if locked is None:
                return None
            chat, parent_row, membership = locked.selected, locked.catalog, locked.selected_membership
            if runtime_scope_from_locked(locked, require_open=False) is None:
                return None
            if archived is True:
                assert_no_active_runtime(db, organization_id=organization_uuid, project_id=project_uuid, chat_session_id=chat.id)
            if membership is None:
                if archived is not None:
                    chat.archived_at = _now() if archived else None
                if normalized_title is not None:
                    chat.title = normalized_title
                chat.updated_at = _now()
                db.commit()
                return self._chat_session_summary(chat)
            if parent_row is None or parent_row.status != "active":
                return None

            if archived is True:
                if chat.archived_at is None and membership.is_open:
                    open_count = db.scalar(
                        select(func.count(ProjectSessionChat.id))
                        .join(
                            ChatSession,
                            ChatSession.id == ProjectSessionChat.chat_session_id,
                        )
                        .where(
                            ProjectSessionChat.project_session_id == parent_row.id,
                            ProjectSessionChat.is_open.is_(True),
                            ChatSession.status == "active",
                            ChatSession.archived_at.is_(None),
                        )
                    ) or 0
                    if open_count <= 1:
                        raise SessionChatError(
                            "last_open_chat_required",
                            "A project session must keep at least one chat open.",
                        )
                membership.is_open = False
                membership.updated_at = _now()
                chat.archived_at = chat.archived_at or _now()
            elif archived is False and chat.archived_at is not None:
                open_count = db.scalar(
                    select(func.count(ProjectSessionChat.id))
                    .join(
                        ChatSession,
                        ChatSession.id == ProjectSessionChat.chat_session_id,
                    )
                    .where(
                        ProjectSessionChat.project_session_id == parent_row.id,
                        ProjectSessionChat.is_open.is_(True),
                        ChatSession.status == "active",
                        ChatSession.archived_at.is_(None),
                    )
                ) or 0
                if open_count >= MAX_OPEN_SESSION_CHATS:
                    raise SessionChatError(
                        "open_chat_limit",
                        f"A project session can have at most {MAX_OPEN_SESSION_CHATS} open chats.",
                    )
                membership.is_open = True
                membership.updated_at = _now()
                chat.archived_at = None

            if normalized_title is not None:
                chat.title = normalized_title
            chat.updated_at = _now()
            parent_row.updated_at = _now()
            db.commit()
            return self._chat_session_summary(chat)

    def resolve_chat(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        session_hash: str,
        chat_hash: str | None,
        require_open: bool = True,
    ) -> dict[str, Any] | None:
        parent = self.ensure_project_session(
            organization_id=organization_id,
            project_id=project_id,
            session_hash=session_hash,
        )
        if parent is None:
            return None
        with self._lock, self._sessions() as db:
            conditions = [
                ProjectSessionChat.project_session_id == _uuid(parent["id"]),
                ChatSession.status == "active",
                ChatSession.archived_at.is_(None),
            ]
            normalized_chat_hash = str(chat_hash or "").strip()
            if normalized_chat_hash:
                conditions.append(ProjectSessionChat.chat_hash == normalized_chat_hash)
            else:
                conditions.append(ProjectSessionChat.is_main.is_(True))
            if require_open:
                conditions.append(ProjectSessionChat.is_open.is_(True))
            row = db.execute(
                select(ProjectSessionChat, ChatSession)
                .join(ChatSession, ChatSession.id == ProjectSessionChat.chat_session_id)
                .where(*conditions)
            ).one_or_none()
            if row is None:
                return None
            membership, chat = row
            result = self._chat_summary(parent["session_hash"], membership, chat)
            result["chat_session_id"] = str(chat.id)
            result["chat_session_hash"] = chat.session_hash
            return result

    def bundle_catalog_for_chat_session(
        self,
        chat_session_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        """Resolve one internal chat ID to its complete parent/chat catalog."""

        with self._lock, self._sessions() as db:
            row = db.execute(
                select(ProjectSession, ProjectSessionChat, ChatSession)
                .join(
                    ProjectSessionChat,
                    ProjectSessionChat.project_session_id == ProjectSession.id,
                )
                .join(ChatSession, ChatSession.id == ProjectSessionChat.chat_session_id)
                .where(
                    ProjectSessionChat.chat_session_id == _uuid(chat_session_id),
                    ProjectSession.status == "active",
                    ChatSession.status == "active",
                )
            ).one_or_none()
            if row is None:
                return None
            parent, membership, _chat = row
            catalog = self._bundle_catalog_summary(db, parent)
            catalog.update(
                {
                    "organization_id": str(parent.organization_id),
                    "project_id": str(parent.project_id),
                    "chat_hash": membership.chat_hash,
                    "chat_session_id": str(membership.chat_session_id),
                }
            )
            return catalog

    @staticmethod
    def _project_session_summary(parent: ProjectSession) -> dict[str, Any]:
        return {
            "id": str(parent.id),
            "session_hash": parent.session_hash,
            "organization_id": str(parent.organization_id),
            "project_id": str(parent.project_id),
            "created_by_user_id": str(parent.created_by_user_id),
            "status": parent.status,
            "created_at": parent.created_at.isoformat(),
            "updated_at": parent.updated_at.isoformat(),
        }

    def _catalog_summary(self, db, parent: ProjectSession) -> dict[str, Any]:
        rows = db.execute(
            select(ProjectSessionChat, ChatSession)
            .join(ChatSession, ChatSession.id == ProjectSessionChat.chat_session_id)
            .where(
                ProjectSessionChat.project_session_id == parent.id,
                ChatSession.status == "active",
            )
        ).all()
        items = sorted(
            (
                self._chat_summary(parent.session_hash, membership, chat)
                for membership, chat in rows
            ),
            key=lambda item: (item["position"], item["chat_hash"]),
        )
        return {
            "session_hash": parent.session_hash,
            "items": items,
            "open_chat_hashes": [
                item["chat_hash"]
                for item in items
                if item["is_open"] and item["archived_at"] is None
            ],
        }

    def _bundle_catalog_summary(self, db, parent: ProjectSession) -> dict[str, Any]:
        """Return the internal UUID-bearing catalog used only by the `.pdo` writer."""

        rows = db.execute(
            select(ProjectSessionChat, ChatSession)
            .join(ChatSession, ChatSession.id == ProjectSessionChat.chat_session_id)
            .where(
                ProjectSessionChat.project_session_id == parent.id,
                ChatSession.status == "active",
            )
        ).all()
        items = sorted(
            (
                self._bundle_chat_summary(parent, membership, chat)
                for membership, chat in rows
            ),
            key=lambda item: (item["position"], item["chat_hash"]),
        )
        archived_at = (
            parent.archived_at.isoformat() if parent.archived_at is not None else None
        )
        return {
            "project_session_id": str(parent.id),
            "session_hash": parent.session_hash,
            "created_by_user_id": str(parent.created_by_user_id),
            "status": "archived" if archived_at is not None else "active",
            "archived_at": archived_at,
            "created_at": parent.created_at.isoformat(),
            "updated_at": parent.updated_at.isoformat(),
            "items": items,
            "open_chat_hashes": [
                item["chat_hash"]
                for item in items
                if item["is_open"] and item["archived_at"] is None
            ],
        }

    @staticmethod
    def _bundle_chat_summary(
        parent: ProjectSession,
        membership: ProjectSessionChat,
        chat: ChatSession,
    ) -> dict[str, Any]:
        updated_at = max(membership.updated_at, chat.updated_at)
        return {
            "project_session_id": str(parent.id),
            "project_session_chat_id": str(membership.id),
            "chat_session_id": str(chat.id),
            "chat_session_hash": chat.session_hash,
            "created_by_user_id": str(chat.created_by_user_id),
            "session_hash": parent.session_hash,
            "chat_hash": membership.chat_hash,
            "title": str(chat.title or "").strip(),
            "position": membership.position,
            "is_main": membership.is_main,
            "is_open": membership.is_open,
            "status": chat.status,
            "archived_at": chat.archived_at.isoformat()
            if chat.archived_at is not None
            else None,
            "created_at": membership.created_at.isoformat(),
            "updated_at": updated_at.isoformat(),
        }

    @staticmethod
    def _chat_session_summary(chat: ChatSession) -> dict[str, Any]:
        return {
            "id": str(chat.id),
            "session_hash": chat.session_hash,
            "organization_id": str(chat.organization_id),
            "project_id": str(chat.project_id),
            "created_by_user_id": str(chat.created_by_user_id),
            "title": chat.title,
            "mode": chat.mode,
            "status": chat.status,
            "created_at": chat.created_at.isoformat(),
            "updated_at": chat.updated_at.isoformat(),
            "archived_at": chat.archived_at.isoformat()
            if chat.archived_at is not None
            else None,
        }

    @staticmethod
    def _chat_summary(
        session_hash: str,
        membership: ProjectSessionChat,
        chat: ChatSession,
    ) -> dict[str, Any]:
        return {
            "session_hash": session_hash,
            "chat_hash": membership.chat_hash,
            "title": str(chat.title or "").strip(),
            "position": membership.position,
            "is_main": membership.is_main,
            "is_open": membership.is_open,
            "has_unread": False,
            "status": chat.status,
            "archived_at": chat.archived_at.isoformat()
            if chat.archived_at is not None
            else None,
        }
