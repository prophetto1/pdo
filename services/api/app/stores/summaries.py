"""Per-channel summary store — agents write, everyone reads."""

import json
import time
import threading
import uuid
from pathlib import Path

from sqlalchemy import Float, ForeignKey, String, Text, Uuid, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base
from app.stores.identity_db import ChatSession

MAX_CHARS = 1000


class SummaryStore:
    def __init__(self, path: str):
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._summaries: dict[str, dict] = {}  # channel → summary dict
        self._lock = threading.Lock()
        self._load()

    def _load(self):
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text("utf-8"))
            if isinstance(raw, dict):
                self._summaries = raw
        except (json.JSONDecodeError, KeyError):
            self._summaries = {}

    def _save(self):
        self._path.write_text(
            json.dumps(self._summaries, indent=2, ensure_ascii=False) + "\n",
            "utf-8",
        )

    def get(self, channel: str) -> dict | None:
        with self._lock:
            entry = self._summaries.get(channel)
            return dict(entry) if entry else None

    def get_all(self) -> dict:
        with self._lock:
            return {ch: dict(s) for ch, s in self._summaries.items()}

    def write(self, channel: str, text: str, author: str, message_id: int = 0,
              uid: str | None = None, updated_at: float | None = None) -> dict | None:
        text = text.strip()
        if not text:
            return None
        if len(text) > MAX_CHARS:
            return None  # Caller should inform the agent
        with self._lock:
            entry = {
                "uid": uid or str(uuid.uuid4()),
                "text": text,
                "author": author,
                "updated_at": updated_at if updated_at is not None else time.time(),
                "message_id": message_id,
            }
            self._summaries[channel] = entry
            self._save()
            return dict(entry)

    def delete(self, channel: str) -> bool:
        with self._lock:
            if channel in self._summaries:
                del self._summaries[channel]
                self._save()
                return True
            return False


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class ChatSummary(Base):
    __tablename__ = "chat_summaries"

    chat_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("chat_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    channel: Mapped[str] = mapped_column(String(80), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    uid: Mapped[str] = mapped_column(String(80), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    author: Mapped[str] = mapped_column(String(120), nullable=False)
    message_id: Mapped[int] = mapped_column(nullable=False, default=0)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)


class SqlAlchemySummaryStore:
    def __init__(
        self,
        database_url: str | Engine,
        *,
        chat_session_id: str | uuid.UUID | None = None,
        organization_id: str | uuid.UUID | None = None,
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
        self._chat_session_id = _uuid(chat_session_id) if chat_session_id is not None else None
        self._organization_id = _uuid(organization_id) if organization_id is not None else None
        self._lock = threading.Lock()

    def for_chat_session(
        self,
        chat_session_id: str | uuid.UUID,
        *,
        organization_id: str | uuid.UUID | None = None,
    ) -> "SqlAlchemySummaryStore":
        return SqlAlchemySummaryStore(
            self._engine,
            chat_session_id=chat_session_id,
            organization_id=organization_id or self._organization_id,
        )

    def _resolve_chat_channel(self, args: tuple) -> tuple[uuid.UUID, str]:
        if len(args) == 1 and self._chat_session_id is not None:
            return self._chat_session_id, str(args[0] or "general")
        if len(args) == 2:
            return _uuid(args[0]), str(args[1] or "general")
        raise TypeError("chat_session_id and channel are required")

    def _workspace_for_chat(
        self,
        session,
        chat_session_id: uuid.UUID,
        organization_id: str | uuid.UUID | None,
    ) -> uuid.UUID:
        if organization_id is not None:
            return _uuid(organization_id)
        if self._organization_id is not None:
            return self._organization_id
        found = session.scalar(
            select(ChatSession.organization_id).where(ChatSession.id == chat_session_id)
        )
        if found is None:
            raise ValueError("chat session not found")
        return found

    def get(self, *args) -> dict | None:
        chat_session_id, channel = self._resolve_chat_channel(args)
        with self._lock, self._sessions() as session:
            row = session.get(ChatSummary, (chat_session_id, channel))
            return self._dict(row) if row else None

    def get_all(self, chat_session_id: str | uuid.UUID | None = None) -> dict:
        resolved = _uuid(chat_session_id) if chat_session_id is not None else self._chat_session_id
        if resolved is None:
            raise TypeError("chat_session_id is required")
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(ChatSummary)
                .where(ChatSummary.chat_session_id == resolved)
                .order_by(ChatSummary.channel)
            ).all()
            return {row.channel: self._dict(row) for row in rows}

    def write(
        self,
        *args,
        message_id: int = 0,
        uid: str | None = None,
        updated_at: float | None = None,
        organization_id: str | uuid.UUID | None = None,
    ) -> dict | None:
        if len(args) == 3 and self._chat_session_id is not None:
            chat_session_id = self._chat_session_id
            channel, text, author = args
        elif len(args) == 4:
            chat_session_id = _uuid(args[0])
            channel, text, author = args[1:]
        else:
            raise TypeError("chat_session_id, channel, text, and author are required")

        clean_text = str(text or "").strip()
        if not clean_text or len(clean_text) > MAX_CHARS:
            return None
        channel_name = str(channel or "general")
        now = time.time()
        with self._lock, self._sessions() as session:
            row = session.get(ChatSummary, (chat_session_id, channel_name))
            if row is None:
                row = ChatSummary(
                    chat_session_id=chat_session_id,
                    channel=channel_name,
                    organization_id=self._workspace_for_chat(session, chat_session_id, organization_id),
                    uid=uid or str(uuid.uuid4()),
                    created_at=now,
                )
                session.add(row)
            row.text = clean_text
            row.author = str(author or "")
            row.message_id = int(message_id or 0)
            row.updated_at = updated_at if updated_at is not None else now
            session.commit()
            return self._dict(row)

    def delete(self, *args) -> bool:
        chat_session_id, channel = self._resolve_chat_channel(args)
        with self._lock, self._sessions() as session:
            row = session.get(ChatSummary, (chat_session_id, channel))
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def _dict(self, row: ChatSummary) -> dict:
        return {
            "uid": row.uid,
            "text": row.text,
            "author": row.author,
            "updated_at": row.updated_at,
            "message_id": row.message_id,
        }
