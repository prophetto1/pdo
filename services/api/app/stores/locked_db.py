"""SQLAlchemy-backed store for right-rail locked notes (session-scoped).

Mirrors app.stores.locked.LockedStore so it can be swapped in via
create_locked_store() in postgres mode without changing any callers.
Locked items are durable, session-scoped coordination records.
"""

from __future__ import annotations

import threading
import time
import uuid

from sqlalchemy import Float, ForeignKey, Integer, String, Uuid, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base
from app.stores.locked import (
    MAX_LOCKED_DETAILS_CHARS,
    MAX_LOCKED_REASON_CHARS,
    MAX_LOCKED_TEXT_CHARS,
)


class LockedItem(Base):
    __tablename__ = "locked_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    uid: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    text: Mapped[str] = mapped_column(String(MAX_LOCKED_TEXT_CHARS), nullable=False)
    details: Mapped[str] = mapped_column(String(MAX_LOCKED_DETAILS_CHARS), nullable=False, default="")
    reason: Mapped[str] = mapped_column(String(MAX_LOCKED_REASON_CHARS), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)
    archived_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class SqlAlchemyLockedStore:
    """Postgres-backed, session-scoped equivalent of LockedStore."""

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
        self._callbacks: list = []

    def on_change(self, callback):
        self._callbacks.append(callback)

    def _fire(self, action: str, item: dict):
        for cb in self._callbacks:
            try:
                cb(action, item)
            except Exception:
                pass

    def _get(self, session: Session, chat_session_id: str, locked_id: int) -> LockedItem | None:
        return session.scalar(
            select(LockedItem).where(
                LockedItem.id == locked_id,
                LockedItem.chat_session_id == uuid.UUID(chat_session_id),
            )
        )

    def _dict(self, item: LockedItem) -> dict:
        data = {
            "id": item.id,
            "uid": item.uid,
            "chat_session_id": str(item.chat_session_id),
            "text": item.text,
            "details": item.details,
            "reason": item.reason,
            "status": item.status,
            "created_by": item.created_by,
            "updated_by": item.updated_by,
            "created_at": item.created_at,
            "updated_at": item.updated_at,
        }
        if item.archived_at is not None:
            data["archived_at"] = item.archived_at
        return data

    def list_all(self, chat_session_id: str, status: str | None = None) -> list[dict]:
        with self._lock, self._sessions() as session:
            stmt = select(LockedItem).where(
                LockedItem.chat_session_id == uuid.UUID(chat_session_id)
            )
            if status:
                stmt = stmt.where(LockedItem.status == status)
            items = session.scalars(stmt.order_by(LockedItem.id)).all()
            return [self._dict(item) for item in items]

    def get(self, chat_session_id: str, locked_id: int) -> dict | None:
        with self._lock, self._sessions() as session:
            item = self._get(session, chat_session_id, locked_id)
            return self._dict(item) if item else None

    def create(
        self,
        chat_session_id: str,
        text: str,
        created_by: str,
        reason: str = "",
        details: str = "",
    ) -> dict | None:
        text = text.strip()[:MAX_LOCKED_TEXT_CHARS]
        details = details.strip()[:MAX_LOCKED_DETAILS_CHARS]
        reason = reason.strip()[:MAX_LOCKED_REASON_CHARS]
        if not text:
            return None
        now = time.time()
        author = created_by.strip() or "unknown"
        with self._lock, self._sessions() as session:
            item = LockedItem(
                chat_session_id=uuid.UUID(chat_session_id),
                uid=str(uuid.uuid4()),
                text=text,
                details=details,
                reason=reason,
                status="active",
                created_by=author,
                updated_by=author,
                created_at=now,
                updated_at=now,
            )
            session.add(item)
            session.commit()
            result = self._dict(item)
        self._fire("create", result)
        return result

    def edit(
        self,
        chat_session_id: str,
        locked_id: int,
        *,
        text: str | None = None,
        details: str | None = None,
        reason: str | None = None,
        updated_by: str = "",
    ) -> dict | None:
        with self._lock, self._sessions() as session:
            item = self._get(session, chat_session_id, locked_id)
            if item is None:
                return None
            if text is not None:
                next_text = text.strip()[:MAX_LOCKED_TEXT_CHARS]
                if not next_text:
                    return None
                item.text = next_text
            if details is not None:
                item.details = details.strip()[:MAX_LOCKED_DETAILS_CHARS]
            if reason is not None:
                item.reason = reason.strip()[:MAX_LOCKED_REASON_CHARS]
            item.updated_by = updated_by.strip() or item.updated_by or "unknown"
            item.updated_at = time.time()
            session.commit()
            result = self._dict(item)
        self._fire("update", result)
        return result

    def archive(self, chat_session_id: str, locked_id: int, updated_by: str = "") -> dict | None:
        with self._lock, self._sessions() as session:
            item = self._get(session, chat_session_id, locked_id)
            if item is None:
                return None
            item.status = "archived"
            item.archived_at = time.time()
            item.updated_by = updated_by.strip() or item.updated_by or "unknown"
            item.updated_at = time.time()
            session.commit()
            result = self._dict(item)
        self._fire("update", result)
        return result

    def restore(self, chat_session_id: str, locked_id: int, updated_by: str = "") -> dict | None:
        with self._lock, self._sessions() as session:
            item = self._get(session, chat_session_id, locked_id)
            if item is None:
                return None
            item.status = "active"
            item.archived_at = None
            item.updated_by = updated_by.strip() or item.updated_by or "unknown"
            item.updated_at = time.time()
            session.commit()
            result = self._dict(item)
        self._fire("update", result)
        return result

    def delete(self, chat_session_id: str, locked_id: int) -> dict | None:
        with self._lock, self._sessions() as session:
            item = self._get(session, chat_session_id, locked_id)
            if item is None:
                return None
            result = self._dict(item)
            session.delete(item)
            session.commit()
        self._fire("delete", result)
        return result
