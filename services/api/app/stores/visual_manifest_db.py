"""Postgres-backed visual manifest revision store."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Uuid, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.database import create_database_engine
from app.stores.base import Base


def _now() -> datetime:
    return datetime.now(UTC)


def _to_uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class VisualManifestRevision(Base):
    __tablename__ = "visual_manifest_revisions"
    __table_args__ = (
        Index("ix_visual_manifest_revisions_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    manifest_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class SqlAlchemyVisualManifestStore:
    def __init__(self, database_url: str):
        self._engine = create_database_engine(database_url)
        self._lock = threading.RLock()

    def _sessions(self) -> Session:
        return Session(self._engine, expire_on_commit=False)

    def get_latest_revision(self) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            record = session.scalar(
                select(VisualManifestRevision)
                .order_by(VisualManifestRevision.created_at.desc())
                .limit(1)
            )
            if record is None:
                return None
            return self._revision_dict(record)

    def create_revision(
        self,
        *,
        manifest: dict[str, Any],
        created_by_user_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any]:
        record = VisualManifestRevision(
            manifest_json=json.loads(json.dumps(manifest)),
            created_by_user_id=_to_uuid(created_by_user_id) if created_by_user_id else None,
            created_at=_now(),
        )
        with self._lock, self._sessions() as session:
            session.add(record)
            session.commit()
            session.refresh(record)
            return self._revision_dict(record)

    @staticmethod
    def _revision_dict(record: VisualManifestRevision) -> dict[str, Any]:
        return {
            "revision_id": str(record.id),
            "manifest": record.manifest_json,
            "created_by_user_id": (
                str(record.created_by_user_id) if record.created_by_user_id else None
            ),
            "created_at": record.created_at.isoformat(),
        }
