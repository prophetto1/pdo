"""Postgres authority for project and host scoped dock-location overrides."""

from __future__ import annotations

from datetime import datetime, timezone
import threading
from typing import Any
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class ProjectDockLocation(Base):
    __tablename__ = "project_dock_locations"
    __table_args__ = (
        CheckConstraint("feature IN ('image')", name="ck_project_dock_locations_feature"),
        CheckConstraint(
            "location_kind IN ('project_relative', 'external')",
            name="ck_project_dock_locations_kind",
        ),
        CheckConstraint(
            "(location_kind = 'project_relative' AND project_relative_path IS NOT NULL "
            "AND canonical_root IS NULL) OR "
            "(location_kind = 'external' AND project_relative_path IS NULL "
            "AND canonical_root IS NOT NULL)",
            name="ck_project_dock_locations_shape",
        ),
        ForeignKeyConstraint(
            ["project_id", "organization_id"],
            ["projects.id", "projects.organization_id"],
            ondelete="CASCADE",
            name="fk_project_dock_locations_project_scope",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "host_key",
            "feature",
            name="uq_project_dock_locations_scope",
        ),
        Index(
            "ix_project_dock_locations_project_host",
            "organization_id",
            "project_id",
            "host_key",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    host_key: Mapped[str] = mapped_column(String(160), nullable=False)
    feature: Mapped[str] = mapped_column(String(32), nullable=False)
    location_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    project_relative_path: Mapped[str | None] = mapped_column(Text(), nullable=True)
    canonical_root: Mapped[str | None] = mapped_column(Text(), nullable=True)
    directory_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    selected_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            "users.id",
            ondelete="RESTRICT",
            name="fk_project_dock_locations_selected_by_user",
        ),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
    )


class SqlAlchemyImageDockStore:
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

    def get_location(
        self,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        host_key: str,
        feature: str = "image",
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            row = session.scalar(
                select(ProjectDockLocation).where(
                    ProjectDockLocation.organization_id == _uuid(organization_id),
                    ProjectDockLocation.project_id == _uuid(project_id),
                    ProjectDockLocation.host_key == str(host_key),
                    ProjectDockLocation.feature == str(feature),
                )
            )
            return self._summary(row) if row is not None else None

    def upsert_location(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        host_key: str,
        feature: str,
        location_kind: str,
        project_relative_path: str | None,
        canonical_root: str | None,
        directory_fingerprint: str,
        selected_by_user_id: str | uuid.UUID,
    ) -> dict[str, Any]:
        normalized_host = str(host_key or "").strip()
        normalized_feature = str(feature or "").strip()
        normalized_kind = str(location_kind or "").strip()
        if not normalized_host:
            raise ValueError("host_key is required")
        if normalized_feature != "image":
            raise ValueError("unsupported dock feature")
        if normalized_kind not in {"project_relative", "external"}:
            raise ValueError("unsupported dock location kind")
        relative = str(project_relative_path).strip() if project_relative_path is not None else None
        external = str(canonical_root).strip() if canonical_root is not None else None
        if normalized_kind == "project_relative" and (not relative or external):
            raise ValueError("project-relative locations require only project_relative_path")
        if normalized_kind == "external" and (relative or not external):
            raise ValueError("external locations require only canonical_root")
        fingerprint = str(directory_fingerprint or "").strip().lower()
        if len(fingerprint) != 64 or any(char not in "0123456789abcdef" for char in fingerprint):
            raise ValueError("directory_fingerprint must be a SHA-256 hex digest")

        organization_uuid = _uuid(organization_id)
        project_uuid = _uuid(project_id)
        with self._lock, self._sessions() as session:
            row = session.scalar(
                select(ProjectDockLocation).where(
                    ProjectDockLocation.organization_id == organization_uuid,
                    ProjectDockLocation.project_id == project_uuid,
                    ProjectDockLocation.host_key == normalized_host,
                    ProjectDockLocation.feature == normalized_feature,
                )
            )
            if row is None:
                row = ProjectDockLocation(
                    organization_id=organization_uuid,
                    project_id=project_uuid,
                    host_key=normalized_host,
                    feature=normalized_feature,
                    selected_by_user_id=_uuid(selected_by_user_id),
                )
                session.add(row)
            row.location_kind = normalized_kind
            row.project_relative_path = relative
            row.canonical_root = external
            row.directory_fingerprint = fingerprint
            row.selected_by_user_id = _uuid(selected_by_user_id)
            row.updated_at = _now()
            session.commit()
            return self._summary(row)

    def delete_location(
        self,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        host_key: str,
        feature: str = "image",
    ) -> bool:
        with self._lock, self._sessions() as session:
            row = session.scalar(
                select(ProjectDockLocation).where(
                    ProjectDockLocation.organization_id == _uuid(organization_id),
                    ProjectDockLocation.project_id == _uuid(project_id),
                    ProjectDockLocation.host_key == str(host_key),
                    ProjectDockLocation.feature == str(feature),
                )
            )
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    @staticmethod
    def _summary(row: ProjectDockLocation) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "organization_id": str(row.organization_id),
            "project_id": str(row.project_id),
            "host_key": row.host_key,
            "feature": row.feature,
            "location_kind": row.location_kind,
            "project_relative_path": row.project_relative_path,
            "canonical_root": row.canonical_root,
            "directory_fingerprint": row.directory_fingerprint,
            "selected_by_user_id": str(row.selected_by_user_id),
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(),
        }
