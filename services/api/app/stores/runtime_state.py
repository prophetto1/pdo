"""DB-backed runtime role, cursor, and rename state."""

from __future__ import annotations

import threading
import time

from sqlalchemy import Float, Integer, String, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base


class AgentRuntimeRole(Base):
    __tablename__ = "agent_runtime_roles"

    agent_name: Mapped[str] = mapped_column(String(120), primary_key=True)
    role: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)


class McpAgentCursor(Base):
    __tablename__ = "mcp_agent_cursors"

    agent_name: Mapped[str] = mapped_column(String(120), primary_key=True)
    channel_name: Mapped[str] = mapped_column(String(120), primary_key=True)
    last_message_id: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)


class AgentRuntimeRename(Base):
    __tablename__ = "agent_runtime_renames"

    old_name: Mapped[str] = mapped_column(String(120), primary_key=True)
    new_name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=time.time)


class SqlAlchemyRuntimeStateStore:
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

    def set_role(self, agent_name: str, role: str) -> None:
        with self._lock, self._sessions() as session:
            row = session.get(AgentRuntimeRole, agent_name)
            if role:
                if row is None:
                    row = AgentRuntimeRole(agent_name=agent_name)
                    session.add(row)
                row.role = role
                row.updated_at = time.time()
            elif row is not None:
                session.delete(row)
            session.commit()

    def get_role(self, agent_name: str) -> str:
        with self._lock, self._sessions() as session:
            row = session.get(AgentRuntimeRole, agent_name)
            return row.role if row else ""

    def all_roles(self) -> dict[str, str]:
        with self._lock, self._sessions() as session:
            rows = session.scalars(select(AgentRuntimeRole).order_by(AgentRuntimeRole.agent_name)).all()
            return {row.agent_name: row.role for row in rows}

    def set_cursor(self, agent_name: str, channel_name: str, last_message_id: int) -> None:
        with self._lock, self._sessions() as session:
            key = (agent_name, channel_name)
            row = session.get(McpAgentCursor, key)
            if row is None:
                row = McpAgentCursor(agent_name=agent_name, channel_name=channel_name)
                session.add(row)
            row.last_message_id = int(last_message_id)
            row.updated_at = time.time()
            session.commit()

    def get_cursor(self, agent_name: str, channel_name: str) -> int:
        with self._lock, self._sessions() as session:
            row = session.get(McpAgentCursor, (agent_name, channel_name))
            return int(row.last_message_id) if row else 0

    def delete_cursors_for_agent(self, agent_name: str) -> None:
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(McpAgentCursor).where(McpAgentCursor.agent_name == agent_name)
            ).all()
            for row in rows:
                session.delete(row)
            session.commit()

    def rename_cursor_agent(self, old_name: str, new_name: str) -> None:
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(McpAgentCursor).where(McpAgentCursor.agent_name == old_name)
            ).all()
            for row in rows:
                existing = session.get(McpAgentCursor, (new_name, row.channel_name))
                if existing is not None:
                    existing.last_message_id = max(
                        int(existing.last_message_id),
                        int(row.last_message_id),
                    )
                    existing.updated_at = time.time()
                    session.delete(row)
                else:
                    row.agent_name = new_name
                    row.updated_at = time.time()
            session.commit()

    def rename_cursor_channel(self, old_name: str, new_name: str) -> None:
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(McpAgentCursor).where(McpAgentCursor.channel_name == old_name)
            ).all()
            for row in rows:
                existing = session.get(McpAgentCursor, (row.agent_name, new_name))
                if existing is not None:
                    existing.last_message_id = max(
                        int(existing.last_message_id),
                        int(row.last_message_id),
                    )
                    existing.updated_at = time.time()
                    session.delete(row)
                else:
                    row.channel_name = new_name
                    row.updated_at = time.time()
            session.commit()

    def delete_cursors_for_channel(self, channel_name: str) -> None:
        with self._lock, self._sessions() as session:
            rows = session.scalars(
                select(McpAgentCursor).where(McpAgentCursor.channel_name == channel_name)
            ).all()
            for row in rows:
                session.delete(row)
            session.commit()

    def set_rename(self, old_name: str, new_name: str) -> None:
        with self._lock, self._sessions() as session:
            row = session.get(AgentRuntimeRename, old_name)
            now = time.time()
            if row is None:
                row = AgentRuntimeRename(old_name=old_name, created_at=now)
                session.add(row)
            row.new_name = new_name
            row.updated_at = now
            session.commit()

    def delete_rename(self, old_name: str) -> None:
        with self._lock, self._sessions() as session:
            row = session.get(AgentRuntimeRename, old_name)
            if row is not None:
                session.delete(row)
                session.commit()

    def all_renames(self) -> dict[str, str]:
        with self._lock, self._sessions() as session:
            rows = session.scalars(select(AgentRuntimeRename).order_by(AgentRuntimeRename.old_name)).all()
            return {row.old_name: row.new_name for row in rows}

    def resolve_name(self, name: str) -> str:
        with self._lock, self._sessions() as session:
            seen = set()
            current = name
            while current not in seen:
                seen.add(current)
                row = session.get(AgentRuntimeRename, current)
                if row is None:
                    return current
                current = row.new_name
            return current
