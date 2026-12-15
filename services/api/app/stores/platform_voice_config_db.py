"""Postgres-backed Platform Operator voice config store."""

from __future__ import annotations

import copy
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, Uuid, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.database import create_database_engine
from app.platform_voice_config import CONFIG_KEY, default_config, response_from_record, validate_update
from app.stores.base import Base


def _now() -> datetime:
    return datetime.now(UTC)


def _to_uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class PlatformVoiceConfig(Base):
    __tablename__ = "platform_voice_configs"
    __table_args__ = (Index("ix_platform_voice_configs_updated_at", "updated_at"),)

    config_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    schema_version: Mapped[str] = mapped_column(String(80), nullable=False)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    revision_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )


class SqlAlchemyPlatformVoiceConfigStore:
    def __init__(self, database_url: str):
        self._engine = create_database_engine(database_url)
        self._lock = threading.RLock()

    def _sessions(self) -> Session:
        return Session(self._engine, expire_on_commit=False)

    def get_effective_config(self) -> dict[str, Any]:
        with self._lock, self._sessions() as session:
            record = session.scalar(
                select(PlatformVoiceConfig)
                .where(PlatformVoiceConfig.config_key == CONFIG_KEY)
                .limit(1)
            )
            if record is None:
                return response_from_record(
                    config=default_config(),
                    source="default",
                    revision_id=None,
                    updated_at=None,
                    updated_by_user_id=None,
                )
            return self._record_response(record)

    def save_config(
        self,
        update,
        *,
        updated_by_user_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any]:
        with self._lock, self._sessions() as session:
            record = session.scalar(
                select(PlatformVoiceConfig)
                .where(PlatformVoiceConfig.config_key == CONFIG_KEY)
                .limit(1)
            )
            current = copy.deepcopy(record.config_json) if record is not None else default_config()
            config = validate_update(update, current_config=current)
            now = _now()
            if record is None:
                record = PlatformVoiceConfig(
                    config_key=CONFIG_KEY,
                    schema_version=str(config["schema_version"]),
                    config_json=config,
                    created_at=now,
                    updated_at=now,
                    updated_by_user_id=_to_uuid(updated_by_user_id) if updated_by_user_id else None,
                )
                session.add(record)
            else:
                record.schema_version = str(config["schema_version"])
                record.config_json = config
                record.revision_id = uuid.uuid4()
                record.updated_at = now
                record.updated_by_user_id = _to_uuid(updated_by_user_id) if updated_by_user_id else None
            session.commit()
            session.refresh(record)
            return self._record_response(record)

    @staticmethod
    def _record_response(record: PlatformVoiceConfig) -> dict[str, Any]:
        return response_from_record(
            config=record.config_json,
            source="revision",
            revision_id=str(record.revision_id),
            updated_at=record.updated_at.isoformat(),
            updated_by_user_id=str(record.updated_by_user_id) if record.updated_by_user_id else None,
        )
