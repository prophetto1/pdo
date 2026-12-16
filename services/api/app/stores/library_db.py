"""Project-bound library assets backed by PostgreSQL."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    func,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base
from app.stores.identity_db import ChatMessage, ChatSession, Project


MAX_LIBRARY_UPLOAD_BYTES = 100 * 1024 * 1024
ALLOWED_LIBRARY_SOURCE_TYPES = {
    "manual",
    "chat_artifact",
    "generated_artifact",
    "import",
}
FILE_LIBRARY_SOURCE_TYPES = {"manual", "import"}
CHAT_LIBRARY_SOURCE_TYPES = {"chat_artifact", "generated_artifact"}


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _to_uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class OrganizationLibraryUploadReservation(Base):
    __tablename__ = "organization_library_upload_reservations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_organization_library_uploads_organization_project",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_organization_library_upload_reservations_workspace_status",
            "organization_id",
            "status",
            "created_at",
        ),
        Index(
            "ix_wlur_workspace_project",
            "organization_id",
            "project_id",
        ),
        Index(
            "ix_wlur_workspace_source_chat",
            "organization_id",
            "source_chat_session_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(255), nullable=False)
    expected_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    bucket: Mapped[str] = mapped_column(String(255), nullable=False)
    object_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        nullable=False,
        index=True,
    )
    source_type: Mapped[str] = mapped_column(String(40), nullable=False, default="manual")
    source_chat_session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("chat_sessions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_message_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("chat_messages.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_artifact_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class OrganizationLibraryAsset(Base):
    __tablename__ = "organization_library_assets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_organization_library_assets_organization_project",
            ondelete="RESTRICT",
        ),
        Index("ix_organization_library_assets_workspace_created", "organization_id", "created_at"),
        Index("ix_wla_workspace_project", "organization_id", "project_id"),
        Index(
            "ix_wla_workspace_source_chat",
            "organization_id",
            "source_chat_session_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(255), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    bucket: Mapped[str] = mapped_column(String(255), nullable=False)
    object_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        nullable=False,
        index=True,
    )
    source_type: Mapped[str] = mapped_column(String(40), nullable=False, default="manual")
    source_chat_session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("chat_sessions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_message_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("chat_messages.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_artifact_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    checksum_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ready")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class SqlAlchemyLibraryStore:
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

    def create_upload_reservation(
        self,
        *,
        reservation_id: str | uuid.UUID,
        organization_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        filename: str,
        mime_type: str,
        expected_bytes: int,
        bucket: str,
        object_key: str,
        expires_at: datetime,
        project_id: str | uuid.UUID,
        source_type: str = "manual",
        source_chat_session_id: str | uuid.UUID | None = None,
        source_chat_session_hash: str | None = None,
        source_message_id: str | uuid.UUID | None = None,
        source_artifact_id: str | None = None,
    ) -> dict[str, Any]:
        name = str(filename or "").strip()
        content_type = str(mime_type or "").strip().lower()
        source_kind = str(source_type or "manual").strip().lower()
        if not name:
            raise ValueError("filename is required")
        if not content_type:
            raise ValueError("mime_type is required")
        if expected_bytes <= 0:
            raise ValueError("expected_bytes must be positive")
        if expected_bytes > MAX_LIBRARY_UPLOAD_BYTES:
            raise ValueError(f"file exceeds the {MAX_LIBRARY_UPLOAD_BYTES} byte limit")
        if source_kind not in ALLOWED_LIBRARY_SOURCE_TYPES:
            raise ValueError("source_type is not supported")
        organization_uuid = _to_uuid(organization_id)
        with self._lock, self._sessions() as session:
            scope = self._resolve_library_scope(
                session,
                organization_id=organization_uuid,
                project_id=project_id,
                source_type=source_kind,
                source_chat_session_id=source_chat_session_id,
                source_chat_session_hash=source_chat_session_hash,
                source_message_id=source_message_id,
                source_artifact_id=source_artifact_id,
            )
            reservation = OrganizationLibraryUploadReservation(
                id=_to_uuid(reservation_id),
                organization_id=organization_uuid,
                created_by_user_id=_to_uuid(created_by_user_id),
                filename=name,
                mime_type=content_type,
                expected_bytes=expected_bytes,
                bucket=str(bucket or "").strip() or "r2",
                object_key=str(object_key or "").strip(),
                project_id=scope["project_id"],
                source_type=source_kind,
                source_chat_session_id=scope["source_chat_session_id"],
                source_message_id=scope["source_message_id"],
                source_artifact_id=str(source_artifact_id or "").strip() or None,
                status="pending",
                expires_at=expires_at,
            )
            session.add(reservation)
            session.commit()
            return self._reservation_dict(reservation)

    def _resolve_library_scope(
        self,
        session,
        *,
        organization_id: uuid.UUID,
        project_id: str | uuid.UUID,
        source_type: str,
        source_chat_session_id: str | uuid.UUID | None,
        source_chat_session_hash: str | None,
        source_message_id: str | uuid.UUID | None,
        source_artifact_id: str | None,
    ) -> dict[str, uuid.UUID | None]:
        project_uuid = _to_uuid(project_id)
        chat_session_uuid = (
            _to_uuid(source_chat_session_id) if source_chat_session_id is not None else None
        )
        chat_session_hash = str(source_chat_session_hash or "").strip() or None
        message_uuid = _to_uuid(source_message_id) if source_message_id is not None else None
        source_artifact = str(source_artifact_id or "").strip() or None

        has_chat_provenance = (
            chat_session_uuid is not None
            or chat_session_hash is not None
            or message_uuid is not None
            or source_artifact is not None
        )
        if source_type in FILE_LIBRARY_SOURCE_TYPES and has_chat_provenance:
            raise ValueError("manual/import library assets must not include chat provenance")
        if (
            source_type in CHAT_LIBRARY_SOURCE_TYPES
            and chat_session_uuid is None
            and chat_session_hash is None
            and message_uuid is None
        ):
            raise ValueError("chat artifacts require source chat provenance")

        if chat_session_hash is not None:
            chat_session = session.scalar(
                select(ChatSession).where(
                    ChatSession.organization_id == organization_id,
                    ChatSession.session_hash == chat_session_hash,
                )
            )
            if chat_session is None:
                raise ValueError("source chat session not found in organization")
            if chat_session.project_id != project_uuid:
                raise ValueError("source chat session not found in project")
            if chat_session_uuid is not None and chat_session.id != chat_session_uuid:
                raise ValueError("source chat session id and hash do not match")
            chat_session_uuid = chat_session.id

        if message_uuid is not None:
            message_row = session.execute(
                select(ChatMessage, ChatSession)
                .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
                .where(
                    ChatMessage.id == message_uuid,
                    ChatSession.organization_id == organization_id,
                )
            ).one_or_none()
            if message_row is None:
                raise ValueError("source message not found in organization")
            message, chat_session = message_row
            if chat_session.project_id != project_uuid:
                raise ValueError("source message not found in project")
            if chat_session_uuid is not None and chat_session.id != chat_session_uuid:
                raise ValueError("source message does not belong to source chat session")
            chat_session_uuid = chat_session.id

        if chat_session_uuid is not None:
            chat_session = session.scalar(
                select(ChatSession).where(
                    ChatSession.id == chat_session_uuid,
                    ChatSession.organization_id == organization_id,
                )
            )
            if chat_session is None:
                raise ValueError("source chat session not found in organization")
            if chat_session.project_id != project_uuid:
                raise ValueError("source chat session not found in project")

        project = session.scalar(
            select(Project).where(
                Project.id == project_uuid,
                Project.organization_id == organization_id,
                Project.status == "active",
            )
        )
        if project is None:
            raise ValueError("project not found in organization")

        return {
            "project_id": project_uuid,
            "source_chat_session_id": chat_session_uuid,
            "source_message_id": message_uuid,
        }

    def get_upload_reservation(
        self,
        *,
        organization_id: str | uuid.UUID,
        reservation_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            reservation = session.scalar(
                select(OrganizationLibraryUploadReservation).where(
                    OrganizationLibraryUploadReservation.organization_id == _to_uuid(organization_id),
                    OrganizationLibraryUploadReservation.id == _to_uuid(reservation_id),
                )
            )
            return self._reservation_dict(reservation) if reservation is not None else None

    def complete_upload(
        self,
        *,
        organization_id: str | uuid.UUID,
        reservation_id: str | uuid.UUID,
        byte_size: int,
        checksum_sha256: str | None,
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            reservation = session.scalar(
                select(OrganizationLibraryUploadReservation).where(
                    OrganizationLibraryUploadReservation.organization_id == _to_uuid(organization_id),
                    OrganizationLibraryUploadReservation.id == _to_uuid(reservation_id),
                ).with_for_update()
            )
            if reservation is None:
                return None
            if reservation.status == "completed":
                asset = session.scalar(
                    select(OrganizationLibraryAsset).where(
                        OrganizationLibraryAsset.organization_id == reservation.organization_id,
                        OrganizationLibraryAsset.object_key == reservation.object_key,
                    )
                )
                if asset is None:
                    return None
                chat_session = None
                if asset.source_chat_session_id is not None:
                    chat_session = session.scalar(
                        select(ChatSession).where(ChatSession.id == asset.source_chat_session_id)
                    )
                return self._asset_dict(
                    asset,
                    source_chat_session_hash=chat_session.session_hash if chat_session else None,
                    source_chat_session_title=chat_session.title if chat_session else None,
                )
            if reservation.status != "pending":
                raise ValueError(f"cannot complete a '{reservation.status}' upload")
            if reservation.expires_at < _now():
                reservation.status = "expired"
                session.commit()
                raise ValueError("upload reservation expired")
            if byte_size != reservation.expected_bytes:
                raise ValueError(
                    f"uploaded size {byte_size} does not match expected {reservation.expected_bytes}"
                )

            asset = OrganizationLibraryAsset(
                id=reservation.id,
                organization_id=reservation.organization_id,
                created_by_user_id=reservation.created_by_user_id,
                filename=reservation.filename,
                mime_type=reservation.mime_type,
                byte_size=byte_size,
                bucket=reservation.bucket,
                object_key=reservation.object_key,
                project_id=reservation.project_id,
                source_type=reservation.source_type,
                source_chat_session_id=reservation.source_chat_session_id,
                source_message_id=reservation.source_message_id,
                source_artifact_id=reservation.source_artifact_id,
                checksum_sha256=(checksum_sha256 or "").strip().lower() or None,
                status="ready",
            )
            reservation.status = "completed"
            session.add(asset)
            session.commit()
            chat_session = None
            if asset.source_chat_session_id is not None:
                chat_session = session.scalar(
                    select(ChatSession).where(ChatSession.id == asset.source_chat_session_id)
                )
            return self._asset_dict(
                asset,
                source_chat_session_hash=chat_session.session_hash if chat_session else None,
                source_chat_session_title=chat_session.title if chat_session else None,
            )

    def cancel_upload(
        self,
        *,
        organization_id: str | uuid.UUID,
        reservation_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            reservation = session.scalar(
                select(OrganizationLibraryUploadReservation).where(
                    OrganizationLibraryUploadReservation.organization_id == _to_uuid(organization_id),
                    OrganizationLibraryUploadReservation.id == _to_uuid(reservation_id),
                ).with_for_update()
            )
            if reservation is None:
                return None
            if reservation.status != "pending":
                raise ValueError(f"cannot cancel a '{reservation.status}' upload")
            reservation.status = "cancelled"
            session.commit()
            return self._reservation_dict(reservation)

    def list_assets(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        category: str = "all",
    ) -> list[dict[str, Any]]:
        organization_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        filters = [
            OrganizationLibraryAsset.organization_id == organization_uuid,
            OrganizationLibraryAsset.project_id == project_uuid,
            OrganizationLibraryAsset.status == "ready",
        ]
        category_key = str(category or "all").strip().lower()
        if category_key == "files":
            filters.append(OrganizationLibraryAsset.source_type.in_(FILE_LIBRARY_SOURCE_TYPES))
        elif category_key == "artifacts":
            filters.append(OrganizationLibraryAsset.source_type.in_(CHAT_LIBRARY_SOURCE_TYPES))
        elif category_key != "all":
            raise ValueError("category is not supported")

        with self._sessions() as session:
            rows = session.execute(
                select(
                    OrganizationLibraryAsset,
                    ChatSession.session_hash,
                    ChatSession.title,
                )
                .outerjoin(
                    ChatSession,
                    ChatSession.id == OrganizationLibraryAsset.source_chat_session_id,
                )
                .where(*filters)
                .order_by(OrganizationLibraryAsset.created_at.desc())
            ).all()
            return [
                self._asset_dict(
                    asset,
                    source_chat_session_hash=session_hash,
                    source_chat_session_title=session_title,
                )
                for asset, session_hash, session_title in rows
            ]

    def count_assets_by_project(
        self,
        *,
        organization_id: str | uuid.UUID,
    ) -> dict[str, int]:
        workspace_uuid = _to_uuid(organization_id)
        with self._sessions() as session:
            rows = session.execute(
                select(OrganizationLibraryAsset.project_id, func.count(OrganizationLibraryAsset.id))
                .where(
                    OrganizationLibraryAsset.organization_id == workspace_uuid,
                    OrganizationLibraryAsset.project_id.is_not(None),
                    OrganizationLibraryAsset.status == "ready",
                )
                .group_by(OrganizationLibraryAsset.project_id)
            ).all()
            return {str(project_id): int(count) for project_id, count in rows if project_id}

    def get_asset(
        self,
        *,
        organization_id: str | uuid.UUID,
        asset_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            asset = session.scalar(
                select(OrganizationLibraryAsset).where(
                    OrganizationLibraryAsset.organization_id == _to_uuid(organization_id),
                    OrganizationLibraryAsset.id == _to_uuid(asset_id),
                    OrganizationLibraryAsset.status == "ready",
                )
            )
            if asset is None:
                return None
            chat_session = None
            if asset.source_chat_session_id is not None:
                chat_session = session.scalar(
                    select(ChatSession).where(ChatSession.id == asset.source_chat_session_id)
                )
            return self._asset_dict(
                asset,
                source_chat_session_hash=chat_session.session_hash if chat_session else None,
                source_chat_session_title=chat_session.title if chat_session else None,
            )

    def _reservation_dict(self, reservation: OrganizationLibraryUploadReservation) -> dict[str, Any]:
        return {
            "reservation_id": str(reservation.id),
            "organization_id": str(reservation.organization_id),
            "created_by_user_id": str(reservation.created_by_user_id),
            "filename": reservation.filename,
            "mime_type": reservation.mime_type,
            "expected_bytes": reservation.expected_bytes,
            "bucket": reservation.bucket,
            "object_key": reservation.object_key,
            "project_id": str(reservation.project_id) if reservation.project_id else None,
            "source_type": reservation.source_type,
            "source_chat_session_id": (
                str(reservation.source_chat_session_id)
                if reservation.source_chat_session_id
                else None
            ),
            "source_message_id": (
                str(reservation.source_message_id) if reservation.source_message_id else None
            ),
            "source_artifact_id": reservation.source_artifact_id,
            "status": reservation.status,
            "expires_at": _iso(reservation.expires_at),
            "created_at": _iso(reservation.created_at),
            "updated_at": _iso(reservation.updated_at),
        }

    def _asset_dict(
        self,
        asset: OrganizationLibraryAsset,
        *,
        source_chat_session_hash: str | None = None,
        source_chat_session_title: str | None = None,
    ) -> dict[str, Any]:
        return {
            "id": str(asset.id),
            "organization_id": str(asset.organization_id),
            "created_by_user_id": str(asset.created_by_user_id),
            "filename": asset.filename,
            "mime_type": asset.mime_type,
            "byte_size": asset.byte_size,
            "bucket": asset.bucket,
            "object_key": asset.object_key,
            "project_id": str(asset.project_id) if asset.project_id else None,
            "source_type": asset.source_type,
            "source_chat_session_id": (
                str(asset.source_chat_session_id) if asset.source_chat_session_id else None
            ),
            "source_chat_session_hash": source_chat_session_hash,
            "source_chat_session_title": source_chat_session_title,
            "source_message_id": str(asset.source_message_id) if asset.source_message_id else None,
            "source_artifact_id": asset.source_artifact_id,
            "checksum_sha256": asset.checksum_sha256,
            "status": asset.status,
            "created_at": _iso(asset.created_at),
            "updated_at": _iso(asset.updated_at),
        }
