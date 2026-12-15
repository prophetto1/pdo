"""Workspace knowledge bases backed by Postgres."""

from __future__ import annotations

import re
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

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
    func,
    or_,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base
from app.stores.identity_db import Project
from app.stores.library_db import OrganizationLibraryAsset


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _to_uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _normalize_path(value: str | None) -> str:
    path = str(value or "").replace("\\", "/").strip()
    parts = [part.strip() for part in path.split("/") if part.strip()]
    return "/".join(parts)[:1024]


def _join_path(parent_path: str, slug: str) -> str:
    return _normalize_path(f"{parent_path}/{slug}")


def _slugify(value: str | None) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return (slug or "entry")[:160]


class OrganizationKnowledgeBase(Base):
    __tablename__ = "organization_knowledge_bases"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_organization_knowledge_bases_organization_project",
            ondelete="CASCADE",
        ),
        Index("ix_organization_knowledge_bases_workspace_created", "organization_id", "created_at"),
        Index("ix_organization_knowledge_bases_workspace_name", "organization_id", "name"),
        Index(
            "ix_organization_knowledge_bases_project_updated",
            "organization_id",
            "project_id",
            "updated_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class OrganizationKnowledgeBaseDocument(Base):
    __tablename__ = "organization_knowledge_base_documents"
    __table_args__ = (
        UniqueConstraint(
            "knowledge_base_id",
            "asset_id",
            name="uq_organization_knowledge_base_documents_kb_asset",
        ),
        Index(
            "ix_organization_knowledge_base_documents_kb_created",
            "knowledge_base_id",
            "created_at",
        ),
        Index(
            "ix_organization_knowledge_base_documents_workspace_created",
            "organization_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    knowledge_base_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organization_knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organization_library_assets.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    ingest_status: Mapped[str] = mapped_column(String(32), nullable=False, default="ready")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class OrganizationKnowledgeBaseEntry(Base):
    __tablename__ = "organization_knowledge_base_entries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_organization_knowledge_base_entries_organization_project",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "knowledge_base_id",
            "parent_path",
            "kind",
            "slug",
            name="uq_organization_knowledge_base_entries_kb_path_kind_slug",
        ),
        CheckConstraint(
            "kind IN ('folder', 'entry')",
            name="ck_organization_knowledge_base_entries_kind",
        ),
        CheckConstraint(
            "visibility IN ('private', 'organization')",
            name="ck_organization_knowledge_base_entries_visibility",
        ),
        Index(
            "ix_organization_knowledge_base_entries_kb_parent",
            "knowledge_base_id",
            "parent_path",
            "kind",
        ),
        Index(
            "ix_organization_knowledge_base_entries_project_updated",
            "organization_id",
            "project_id",
            "updated_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    knowledge_base_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organization_knowledge_bases.id", ondelete="CASCADE"),
        nullable=False,
    )
    parent_path: Mapped[str] = mapped_column(String(1024), nullable=False, default="")
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(160), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    visibility: Mapped[str] = mapped_column(String(32), nullable=False, default="private")
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SqlAlchemyKnowledgeBaseStore:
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

    def list_knowledge_bases(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID | None = None,
        include_organization_wide: bool = False,
        search: str | None = None,
    ) -> list[dict[str, Any]]:
        organization_uuid = _to_uuid(organization_id)
        filters = [
            OrganizationKnowledgeBase.organization_id == organization_uuid,
            OrganizationKnowledgeBase.status == "active",
        ]
        if project_id is not None:
            project_uuid = _to_uuid(project_id)
            if include_organization_wide:
                filters.append(
                    or_(
                        OrganizationKnowledgeBase.project_id.is_(None),
                        OrganizationKnowledgeBase.project_id == project_uuid,
                    )
                )
            else:
                filters.append(OrganizationKnowledgeBase.project_id == project_uuid)
        else:
            filters.append(OrganizationKnowledgeBase.project_id.is_(None))
        needle = str(search or "").strip()
        if needle:
            pattern = f"%{needle}%"
            filters.append(
                or_(
                    OrganizationKnowledgeBase.name.ilike(pattern),
                    OrganizationKnowledgeBase.description.ilike(pattern),
                )
            )
        with self._sessions() as session:
            rows = session.execute(
                select(
                    OrganizationKnowledgeBase,
                    func.count(OrganizationKnowledgeBaseDocument.id).label("document_count"),
                )
                .outerjoin(
                    OrganizationKnowledgeBaseDocument,
                    OrganizationKnowledgeBaseDocument.knowledge_base_id == OrganizationKnowledgeBase.id,
                )
                .where(*filters)
                .group_by(OrganizationKnowledgeBase.id)
                .order_by(
                    OrganizationKnowledgeBase.updated_at.desc(),
                    OrganizationKnowledgeBase.created_at.desc(),
                )
            ).all()
            return [
                self._knowledge_base_dict(kb, document_count=int(document_count or 0))
                for kb, document_count in rows
            ]

    def create_knowledge_base(
        self,
        *,
        organization_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        name: str,
        description: str,
        project_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any]:
        title = str(name or "").strip()
        if not title:
            raise ValueError("name is required")
        organization_uuid = _to_uuid(organization_id)
        project_uuid: uuid.UUID | None = None
        with self._lock, self._sessions() as session:
            if project_id is not None:
                project_uuid = _to_uuid(project_id)
                project = session.scalar(
                    select(Project).where(
                        Project.organization_id == organization_uuid,
                        Project.id == project_uuid,
                        Project.status == "active",
                    )
                )
                if project is None:
                    raise ValueError("project not found")
            kb = OrganizationKnowledgeBase(
                organization_id=organization_uuid,
                project_id=project_uuid,
                created_by_user_id=_to_uuid(created_by_user_id),
                name=title,
                description=str(description or "").strip(),
                status="active",
            )
            try:
                session.add(kb)
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("knowledge base could not be created") from exc
            return self._knowledge_base_dict(kb, document_count=0)

    def get_knowledge_base_detail(
        self,
        *,
        organization_id: str | uuid.UUID,
        knowledge_base_id: str | uuid.UUID,
        project_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any] | None:
        organization_uuid = _to_uuid(organization_id)
        with self._sessions() as session:
            kb = self._get_knowledge_base(
                session,
                organization_id=organization_uuid,
                knowledge_base_id=knowledge_base_id,
                project_id=project_id,
            )
            if kb is None:
                return None
            documents = session.execute(
                select(OrganizationKnowledgeBaseDocument, OrganizationLibraryAsset)
                .join(
                    OrganizationLibraryAsset,
                    OrganizationLibraryAsset.id == OrganizationKnowledgeBaseDocument.asset_id,
                )
                .where(
                    OrganizationKnowledgeBaseDocument.organization_id == organization_uuid,
                    OrganizationKnowledgeBaseDocument.knowledge_base_id == kb.id,
                )
                .order_by(OrganizationKnowledgeBaseDocument.created_at.desc())
            ).all()
            document_items = [
                self._knowledge_base_document_dict(document, asset)
                for document, asset in documents
            ]
            return {
                "knowledge_base": self._knowledge_base_dict(kb, document_count=len(document_items)),
                "documents": document_items,
            }

    def add_knowledge_base_document(
        self,
        *,
        organization_id: str | uuid.UUID,
        knowledge_base_id: str | uuid.UUID,
        asset_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        title: str | None = None,
        project_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any] | None:
        organization_uuid = _to_uuid(organization_id)
        with self._lock, self._sessions() as session:
            kb = self._get_knowledge_base(
                session,
                organization_id=organization_uuid,
                knowledge_base_id=knowledge_base_id,
                project_id=project_id,
            )
            if kb is None:
                return None
            asset = session.scalar(
                select(OrganizationLibraryAsset).where(
                    OrganizationLibraryAsset.organization_id == organization_uuid,
                    OrganizationLibraryAsset.id == _to_uuid(asset_id),
                    OrganizationLibraryAsset.status == "ready",
                )
            )
            if asset is None:
                raise ValueError("library asset not found")
            document = OrganizationKnowledgeBaseDocument(
                knowledge_base_id=kb.id,
                organization_id=kb.organization_id,
                asset_id=asset.id,
                created_by_user_id=_to_uuid(created_by_user_id),
                title=str(title or "").strip() or asset.filename,
                ingest_status="ready",
            )
            try:
                session.add(document)
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("asset already linked to this knowledge base") from exc
            return self._knowledge_base_document_dict(document, asset)

    def list_knowledge_entries(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        knowledge_base_id: str | uuid.UUID,
        parent_path: str | None = None,
        kind: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]] | None:
        organization_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        if kind is not None and kind not in {"folder", "entry"}:
            raise ValueError("invalid knowledge entry kind")
        with self._sessions() as session:
            kb = self._get_knowledge_base(
                session,
                organization_id=organization_uuid,
                knowledge_base_id=knowledge_base_id,
                project_id=project_uuid,
            )
            if kb is None:
                return None
            filters = [
                OrganizationKnowledgeBaseEntry.organization_id == organization_uuid,
                OrganizationKnowledgeBaseEntry.knowledge_base_id == kb.id,
                OrganizationKnowledgeBaseEntry.deleted_at.is_(None),
                OrganizationKnowledgeBaseEntry.status == "active",
                or_(
                    OrganizationKnowledgeBaseEntry.project_id.is_(None),
                    OrganizationKnowledgeBaseEntry.project_id == project_uuid,
                ),
            ]
            if parent_path is not None:
                filters.append(
                    OrganizationKnowledgeBaseEntry.parent_path == _normalize_path(parent_path)
                )
            if kind is not None:
                filters.append(OrganizationKnowledgeBaseEntry.kind == kind)
            needle = str(search or "").strip()
            if needle:
                pattern = f"%{needle}%"
                filters.append(
                    or_(
                        OrganizationKnowledgeBaseEntry.title.ilike(pattern),
                        OrganizationKnowledgeBaseEntry.content.ilike(pattern),
                    )
                )
            rows = session.scalars(
                select(OrganizationKnowledgeBaseEntry)
                .where(*filters)
                .order_by(
                    OrganizationKnowledgeBaseEntry.kind.desc(),
                    OrganizationKnowledgeBaseEntry.title.asc(),
                    OrganizationKnowledgeBaseEntry.updated_at.desc(),
                )
                .limit(max(1, min(limit, 200)))
                .offset(max(0, offset))
            ).all()
            return [self._knowledge_entry_dict(entry) for entry in rows]

    def create_knowledge_entry(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        knowledge_base_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        kind: str,
        title: str,
        content: str = "",
        slug: str | None = None,
        parent_path: str = "",
        visibility: str = "private",
    ) -> dict[str, Any] | None:
        if kind not in {"folder", "entry"}:
            raise ValueError("invalid knowledge entry kind")
        if visibility not in {"private", "organization"}:
            raise ValueError("invalid knowledge entry visibility")
        entry_title = str(title or "").strip()
        if not entry_title:
            raise ValueError("title is required")
        path = _normalize_path(parent_path)
        organization_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        with self._lock, self._sessions() as session:
            kb = self._get_knowledge_base(
                session,
                organization_id=organization_uuid,
                knowledge_base_id=knowledge_base_id,
                project_id=project_uuid,
            )
            if kb is None:
                return None
            entry_slug = _slugify(slug or entry_title)
            entry_slug = self._unique_entry_slug(
                session,
                knowledge_base_id=kb.id,
                parent_path=path,
                kind=kind,
                requested=entry_slug,
            )
            entry = OrganizationKnowledgeBaseEntry(
                organization_id=organization_uuid,
                project_id=kb.project_id,
                knowledge_base_id=kb.id,
                parent_path=path,
                kind=kind,
                title=entry_title,
                slug=entry_slug,
                content=str(content or ""),
                status="active",
                visibility=visibility,
                created_by_user_id=_to_uuid(created_by_user_id),
            )
            try:
                session.add(entry)
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("knowledge entry could not be created") from exc
            return self._knowledge_entry_dict(entry)

    def get_knowledge_entry(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        knowledge_base_id: str | uuid.UUID,
        entry_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            entry = self._get_knowledge_entry(
                session,
                organization_id=organization_id,
                project_id=project_id,
                knowledge_base_id=knowledge_base_id,
                entry_id=entry_id,
            )
            return self._knowledge_entry_dict(entry) if entry is not None else None

    def update_knowledge_entry(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        knowledge_base_id: str | uuid.UUID,
        entry_id: str | uuid.UUID,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        allowed = {"title", "content", "slug", "parent_path", "status", "visibility"}
        unexpected = set(updates) - allowed
        if unexpected:
            raise ValueError(f"unsupported knowledge entry fields: {sorted(unexpected)}")
        with self._lock, self._sessions() as session:
            entry = self._get_knowledge_entry(
                session,
                organization_id=organization_id,
                project_id=project_id,
                knowledge_base_id=knowledge_base_id,
                entry_id=entry_id,
            )
            if entry is None:
                return None
            if "title" in updates:
                title = str(updates["title"] or "").strip()
                if not title:
                    raise ValueError("title is required")
                entry.title = title
            if "content" in updates:
                entry.content = str(updates["content"] or "")
            if "parent_path" in updates:
                entry.parent_path = _normalize_path(updates["parent_path"])
            if "status" in updates:
                status_value = str(updates["status"] or "").strip()
                if status_value not in {"active", "archived"}:
                    raise ValueError("invalid knowledge entry status")
                entry.status = status_value
            if "visibility" in updates:
                visibility = str(updates["visibility"] or "").strip()
                if visibility not in {"private", "organization"}:
                    raise ValueError("invalid knowledge entry visibility")
                entry.visibility = visibility
            if "slug" in updates:
                requested = _slugify(updates["slug"])
                entry.slug = self._unique_entry_slug(
                    session,
                    knowledge_base_id=entry.knowledge_base_id,
                    parent_path=entry.parent_path,
                    kind=entry.kind,
                    requested=requested,
                    exclude_id=entry.id,
                )
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("knowledge entry could not be updated") from exc
            return self._knowledge_entry_dict(entry)

    def delete_knowledge_entry(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        knowledge_base_id: str | uuid.UUID,
        entry_id: str | uuid.UUID,
    ) -> bool:
        with self._lock, self._sessions() as session:
            entry = self._get_knowledge_entry(
                session,
                organization_id=organization_id,
                project_id=project_id,
                knowledge_base_id=knowledge_base_id,
                entry_id=entry_id,
            )
            if entry is None:
                return False
            if entry.kind == "folder":
                folder_path = _join_path(entry.parent_path, entry.slug)
                child = session.scalar(
                    select(OrganizationKnowledgeBaseEntry.id).where(
                        OrganizationKnowledgeBaseEntry.knowledge_base_id == entry.knowledge_base_id,
                        OrganizationKnowledgeBaseEntry.parent_path == folder_path,
                        OrganizationKnowledgeBaseEntry.deleted_at.is_(None),
                    ).limit(1)
                )
                if child is not None:
                    raise ValueError("folder is not empty")
            entry.deleted_at = _now()
            session.commit()
            return True

    def _get_knowledge_base(
        self,
        session,
        *,
        organization_id: str | uuid.UUID,
        knowledge_base_id: str | uuid.UUID,
        project_id: str | uuid.UUID | None = None,
    ) -> OrganizationKnowledgeBase | None:
        query = select(OrganizationKnowledgeBase).where(
            OrganizationKnowledgeBase.organization_id == _to_uuid(organization_id),
            OrganizationKnowledgeBase.id == _to_uuid(knowledge_base_id),
            OrganizationKnowledgeBase.status == "active",
        )
        if project_id is not None:
            query = query.where(
                or_(
                    OrganizationKnowledgeBase.project_id.is_(None),
                    OrganizationKnowledgeBase.project_id == _to_uuid(project_id),
                )
            )
        else:
            query = query.where(OrganizationKnowledgeBase.project_id.is_(None))
        return session.scalar(query)

    def _get_knowledge_entry(
        self,
        session,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        knowledge_base_id: str | uuid.UUID,
        entry_id: str | uuid.UUID,
    ) -> OrganizationKnowledgeBaseEntry | None:
        kb = self._get_knowledge_base(
            session,
            organization_id=organization_id,
            knowledge_base_id=knowledge_base_id,
            project_id=project_id,
        )
        if kb is None:
            return None
        return session.scalar(
            select(OrganizationKnowledgeBaseEntry).where(
                OrganizationKnowledgeBaseEntry.organization_id == _to_uuid(organization_id),
                OrganizationKnowledgeBaseEntry.knowledge_base_id == kb.id,
                OrganizationKnowledgeBaseEntry.id == _to_uuid(entry_id),
                OrganizationKnowledgeBaseEntry.deleted_at.is_(None),
                or_(
                    OrganizationKnowledgeBaseEntry.project_id.is_(None),
                    OrganizationKnowledgeBaseEntry.project_id == _to_uuid(project_id),
                ),
            )
        )

    def _unique_entry_slug(
        self,
        session,
        *,
        knowledge_base_id: uuid.UUID,
        parent_path: str,
        kind: str,
        requested: str,
        exclude_id: uuid.UUID | None = None,
    ) -> str:
        base = _slugify(requested)
        candidate = base
        suffix = 2
        while True:
            query = select(OrganizationKnowledgeBaseEntry.id).where(
                OrganizationKnowledgeBaseEntry.knowledge_base_id == knowledge_base_id,
                OrganizationKnowledgeBaseEntry.parent_path == parent_path,
                OrganizationKnowledgeBaseEntry.kind == kind,
                OrganizationKnowledgeBaseEntry.slug == candidate,
            )
            if exclude_id is not None:
                query = query.where(OrganizationKnowledgeBaseEntry.id != exclude_id)
            if session.scalar(query) is None:
                return candidate
            candidate = f"{base}-{suffix}"
            suffix += 1

    def _knowledge_base_dict(
        self,
        knowledge_base: OrganizationKnowledgeBase,
        *,
        document_count: int,
    ) -> dict[str, Any]:
        return {
            "id": str(knowledge_base.id),
            "organization_id": str(knowledge_base.organization_id),
            "created_by_user_id": str(knowledge_base.created_by_user_id),
            "name": knowledge_base.name,
            "description": knowledge_base.description,
            "status": knowledge_base.status,
            "document_count": document_count,
            "created_at": _iso(knowledge_base.created_at),
            "updated_at": _iso(knowledge_base.updated_at),
            "project_id": str(knowledge_base.project_id) if knowledge_base.project_id else None,
        }

    def _knowledge_entry_dict(
        self,
        entry: OrganizationKnowledgeBaseEntry,
    ) -> dict[str, Any]:
        return {
            "id": str(entry.id),
            "organization_id": str(entry.organization_id),
            "project_id": str(entry.project_id) if entry.project_id else None,
            "knowledge_base_id": str(entry.knowledge_base_id),
            "parent_path": entry.parent_path,
            "kind": entry.kind,
            "title": entry.title,
            "slug": entry.slug,
            "content": entry.content,
            "status": entry.status,
            "visibility": entry.visibility,
            "created_by_user_id": str(entry.created_by_user_id),
            "created_at": _iso(entry.created_at),
            "updated_at": _iso(entry.updated_at),
            "deleted_at": _iso(entry.deleted_at),
        }

    def _knowledge_base_document_dict(
        self,
        document: OrganizationKnowledgeBaseDocument,
        asset: OrganizationLibraryAsset,
    ) -> dict[str, Any]:
        return {
            "id": str(document.id),
            "knowledge_base_id": str(document.knowledge_base_id),
            "organization_id": str(document.organization_id),
            "asset_id": str(document.asset_id),
            "created_by_user_id": str(document.created_by_user_id),
            "title": document.title,
            "ingest_status": document.ingest_status,
            "created_at": _iso(document.created_at),
            "updated_at": _iso(document.updated_at),
            "asset": {
                "id": str(asset.id),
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
                "source_message_id": str(asset.source_message_id) if asset.source_message_id else None,
                "source_artifact_id": asset.source_artifact_id,
                "checksum_sha256": asset.checksum_sha256,
                "status": asset.status,
                "created_at": _iso(asset.created_at),
                "updated_at": _iso(asset.updated_at),
            },
        }
