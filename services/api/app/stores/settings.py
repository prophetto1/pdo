"""DB-backed settings stores for appearance, room, and router state."""

from __future__ import annotations

import threading
import time
import uuid

from sqlalchemy import Float, ForeignKey, Integer, String, Uuid, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base

APPEARANCE_LAYOUTS = {"inset", "floating", "sidebar"}
DEFAULT_APPEARANCE = {
    "selected_theme": "night",
    "fonts": {},
    "type_overrides": {"roles": {}},
    "custom_themes": [],
    "app_shell_layout": "floating",
}
DEFAULT_ROOM = {
    "title": "noname",
    "channels": ["general"],
    "history_limit": "all",
    "custom_roles": [],
}
DEFAULT_ROUTER = {
    "max_agent_hops": 4,
    "default_mention": "none",
    "rules_refresh_interval": 0,
}


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _now() -> float:
    return time.time()


class UserAppearanceSettings(Base):
    __tablename__ = "user_appearance_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    selected_theme: Mapped[str] = mapped_column(String(120), nullable=False, default="night")
    fonts: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    type_overrides: Mapped[dict] = mapped_column(JSONB, nullable=False, default=lambda: {"roles": {}})
    custom_themes: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    app_shell_layout: Mapped[str] = mapped_column(String(32), nullable=False, default="floating")
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class ChatRoomSettings(Base):
    __tablename__ = "chat_room_settings"

    chat_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("chat_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False, default="noname")
    channels: Mapped[list] = mapped_column(JSONB, nullable=False, default=lambda: ["general"])
    history_limit: Mapped[str] = mapped_column(String(32), nullable=False, default="all")
    custom_roles: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class ChatRouterSettings(Base):
    __tablename__ = "chat_router_settings"

    chat_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("chat_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    max_agent_hops: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    default_mention: Mapped[str] = mapped_column(String(120), nullable=False, default="none")
    rules_refresh_interval: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now)


class SqlAlchemySettingsStore:
    def __init__(self, database_url: str | Engine):
        if isinstance(database_url, Engine):
            self._engine = database_url
        else:
            url = normalize_database_url(database_url)
            if not url:
                raise ValueError("database_url is required")
            self._engine = create_database_engine(url)
        self._sessions = sessionmaker(bind=self._engine, autoflush=False, expire_on_commit=False, future=True)
        self._lock = threading.RLock()

    def _workspace_for_chat(self, session, chat_session_id: str | uuid.UUID) -> uuid.UUID:
        row = session.execute(
            select(ChatRoomSettings.organization_id).where(ChatRoomSettings.chat_session_id == _uuid(chat_session_id))
        ).first()
        if row:
            return row[0]
        organization_id = session.execute(
            select(Base.metadata.tables["chat_sessions"].c.organization_id).where(
                Base.metadata.tables["chat_sessions"].c.id == _uuid(chat_session_id)
            )
        ).scalar_one()
        return organization_id

    def get_appearance(self, user_id: str | uuid.UUID) -> dict:
        with self._lock, self._sessions() as session:
            row = session.get(UserAppearanceSettings, _uuid(user_id))
            if row is None:
                return dict(DEFAULT_APPEARANCE)
            return {
                "selected_theme": row.selected_theme,
                "fonts": row.fonts,
                "type_overrides": row.type_overrides,
                "custom_themes": row.custom_themes,
                "app_shell_layout": row.app_shell_layout,
            }

    def save_appearance(self, user_id: str | uuid.UUID, values: dict) -> dict:
        layout = values.get("app_shell_layout", DEFAULT_APPEARANCE["app_shell_layout"])
        if layout not in APPEARANCE_LAYOUTS:
            raise ValueError("invalid app_shell_layout")
        with self._lock, self._sessions() as session:
            key = _uuid(user_id)
            row = session.get(UserAppearanceSettings, key)
            if row is None:
                row = UserAppearanceSettings(user_id=key, created_at=_now())
                session.add(row)
            row.selected_theme = str(values.get("selected_theme", row.selected_theme or "night"))
            row.fonts = values.get("fonts", row.fonts or {})
            row.type_overrides = values.get("type_overrides", row.type_overrides or {"roles": {}})
            row.custom_themes = values.get("custom_themes", row.custom_themes or [])
            row.app_shell_layout = layout
            row.updated_at = _now()
            session.commit()
            return self.get_appearance(key)

    def get_room(self, chat_session_id: str | uuid.UUID) -> dict:
        with self._lock, self._sessions() as session:
            row = session.get(ChatRoomSettings, _uuid(chat_session_id))
            if row is None:
                return dict(DEFAULT_ROOM)
            return {
                "title": row.title,
                "channels": row.channels,
                "history_limit": row.history_limit,
                "custom_roles": row.custom_roles,
            }

    def save_room(self, chat_session_id: str | uuid.UUID, organization_id: str | uuid.UUID, values: dict) -> dict:
        with self._lock, self._sessions() as session:
            key = _uuid(chat_session_id)
            row = session.get(ChatRoomSettings, key)
            if row is None:
                row = ChatRoomSettings(chat_session_id=key, organization_id=_uuid(organization_id), created_at=_now())
                session.add(row)
            row.title = str(values.get("title", row.title or "noname"))[:120]
            row.channels = values.get("channels", row.channels or ["general"])
            row.history_limit = str(values.get("history_limit", row.history_limit or "all"))
            row.custom_roles = values.get("custom_roles", row.custom_roles or [])
            row.updated_at = _now()
            session.commit()
            return self.get_room(key)

    def get_router(self, chat_session_id: str | uuid.UUID) -> dict:
        with self._lock, self._sessions() as session:
            row = session.get(ChatRouterSettings, _uuid(chat_session_id))
            if row is None:
                return dict(DEFAULT_ROUTER)
            return {
                "max_agent_hops": row.max_agent_hops,
                "default_mention": row.default_mention,
                "rules_refresh_interval": row.rules_refresh_interval,
            }

    def save_router(self, chat_session_id: str | uuid.UUID, organization_id: str | uuid.UUID, values: dict) -> dict:
        with self._lock, self._sessions() as session:
            key = _uuid(chat_session_id)
            row = session.get(ChatRouterSettings, key)
            if row is None:
                row = ChatRouterSettings(chat_session_id=key, organization_id=_uuid(organization_id), created_at=_now())
                session.add(row)
            row.max_agent_hops = int(values.get("max_agent_hops", row.max_agent_hops or 4))
            row.default_mention = str(values.get("default_mention", row.default_mention or "none"))[:120]
            row.rules_refresh_interval = int(values.get("rules_refresh_interval", row.rules_refresh_interval or 0))
            row.updated_at = _now()
            session.commit()
            return self.get_router(key)
