"""DB-backed agent hat store."""

from __future__ import annotations

import threading
import time
import uuid

from sqlalchemy import Float, ForeignKey, String, Text, Uuid, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class AgentHat(Base):
    __tablename__ = "agent_hats"

    chat_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), ForeignKey("chat_sessions.id", ondelete="CASCADE"), primary_key=True)
    agent_name: Mapped[str] = mapped_column(String(120), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    svg: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)


class SqlAlchemyHatStore:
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

    def list_all(self, chat_session_id: str | uuid.UUID) -> dict[str, str]:
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(AgentHat).where(AgentHat.chat_session_id == _uuid(chat_session_id)).order_by(AgentHat.agent_name)
            ).all()
            return {row.agent_name: row.svg for row in rows}

    def set(self, chat_session_id: str | uuid.UUID, organization_id: str | uuid.UUID, agent_name: str, svg: str, updated_by_user_id: str | uuid.UUID | None = None) -> dict:
        with self._lock, self._sessions() as session:
            key = (_uuid(chat_session_id), agent_name)
            row = session.get(AgentHat, key)
            if row is None:
                row = AgentHat(chat_session_id=key[0], agent_name=agent_name, organization_id=_uuid(organization_id), svg=svg, created_at=time.time())
                session.add(row)
            row.svg = svg
            row.updated_by_user_id = _uuid(updated_by_user_id) if updated_by_user_id else None
            row.updated_at = time.time()
            session.commit()
            return {"agent_name": row.agent_name, "svg": row.svg}

    def delete(self, chat_session_id: str | uuid.UUID, agent_name: str) -> bool:
        with self._lock, self._sessions() as session:
            row = session.get(AgentHat, (_uuid(chat_session_id), agent_name))
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True