"""Project-private skill catalog, versions, and agent installation state.

Adapted from OpenAgents' WorkspaceSkill / WorkspaceSkillVersion /
AgentSkillInstallation shape at
https://github.com/openagents-org/openagents/tree/4d8890c382ae0951ee29090ace8d292232099a3c
(Apache-2.0). PDO owns project scope, agent identity, and authorization.
"""

from __future__ import annotations

import hashlib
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
    Integer,
    JSON,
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
from app.stores.agent_definitions_db import AgentDefinition
from app.stores.base import Base


SKILL_STATUSES = {"active", "archived"}
INSTALLATION_STATES = {"installed", "error"}
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _to_uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _slugify(value: str | None) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return (slug or "skill")[:160]


def _clean_tags(values: list[str] | tuple[str, ...] | None) -> list[str]:
    result: list[str] = []
    for value in values or []:
        tag = str(value or "").strip()
        if tag and tag not in result:
            result.append(tag)
    return result


def _checksum(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class ProjectSkill(Base):
    __tablename__ = "project_skills"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_skills_organization_project",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "slug",
            name="uq_project_skills_organization_project_slug",
        ),
        CheckConstraint(
            "status IN ('active', 'archived')",
            name="ck_project_skills_status",
        ),
        Index(
            "ix_project_skills_project_status_updated",
            "organization_id",
            "project_id",
            "status",
            "updated_at",
        ),
        Index("ix_project_skills_project_category", "organization_id", "project_id", "category"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    slug: Mapped[str] = mapped_column(String(160), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(80), nullable=False, default="custom")
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    latest_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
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


class ProjectSkillVersion(Base):
    __tablename__ = "project_skill_versions"
    __table_args__ = (
        UniqueConstraint(
            "project_skill_id",
            "version",
            name="uq_project_skill_versions_skill_version",
        ),
        UniqueConstraint(
            "project_skill_id",
            "version_seq",
            name="uq_project_skill_versions_skill_seq",
        ),
        Index(
            "ix_project_skill_versions_skill_seq",
            "project_skill_id",
            "version_seq",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_skill_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("project_skills.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    package_type: Mapped[str] = mapped_column(String(32), nullable=False, default="md")
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    frontmatter: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    changelog: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class ProjectSkillInstallation(Base):
    __tablename__ = "project_skill_installations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_skill_installations_organization_project",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "project_skill_id",
            "agent_definition_id",
            name="uq_project_skill_installations_skill_agent",
        ),
        CheckConstraint(
            "state IN ('installed', 'error')",
            name="ck_project_skill_installations_state",
        ),
        Index(
            "ix_project_skill_installations_project_skill",
            "organization_id",
            "project_id",
            "project_skill_id",
        ),
        Index(
            "ix_project_skill_installations_project_agent",
            "organization_id",
            "project_id",
            "agent_definition_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_skill_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("project_skills.id", ondelete="CASCADE"),
        nullable=False,
    )
    skill_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("project_skill_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    agent_definition_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("agent_definitions.id", ondelete="CASCADE"),
        nullable=False,
    )
    agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="installed")
    installed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    installed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class SqlAlchemySkillStore:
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

    def list_skills(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        search: str | None = None,
        category: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        filters = [
            ProjectSkill.organization_id == _to_uuid(organization_id),
            ProjectSkill.project_id == _to_uuid(project_id),
            ProjectSkill.status == "active",
        ]
        needle = str(search or "").strip()
        if needle:
            tag = func.json_array_elements_text(ProjectSkill.tags).column_valued("skill_tag")
            matching_tag = select(1).where(tag.icontains(needle, autoescape=True)).exists()
            filters.append(
                or_(
                    ProjectSkill.name.icontains(needle, autoescape=True),
                    ProjectSkill.summary.icontains(needle, autoescape=True),
                    ProjectSkill.slug.icontains(needle, autoescape=True),
                    matching_tag,
                )
            )
        category_value = str(category or "").strip()
        if category_value:
            filters.append(ProjectSkill.category == category_value)
        with self._sessions() as session:
            rows = session.execute(
                select(ProjectSkill, ProjectSkillVersion)
                .outerjoin(
                    ProjectSkillVersion,
                    ProjectSkillVersion.id == ProjectSkill.latest_version_id,
                )
                .where(*filters)
                .order_by(ProjectSkill.updated_at.desc(), ProjectSkill.name.asc())
                .limit(max(1, min(limit, 200)))
                .offset(max(0, offset))
            ).all()
            return [
                self._skill_dict(skill, latest=version)
                for skill, version in rows
            ]

    def create_skill(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        name: str,
        slug: str | None = None,
        summary: str = "",
        category: str = "custom",
        tags: list[str] | tuple[str, ...] | None = None,
        content: str | None = None,
        version: str | None = None,
        changelog: str = "",
    ) -> dict[str, Any]:
        skill_name = str(name or "").strip()
        if not skill_name:
            raise ValueError("name is required")
        organization_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        with self._lock, self._sessions() as session:
            slug = self._unique_slug(
                session, organization_uuid, project_uuid, _slugify(slug or skill_name)
            )
            skill = ProjectSkill(
                organization_id=organization_uuid,
                project_id=project_uuid,
                slug=slug,
                name=skill_name,
                summary=str(summary or "").strip(),
                category=str(category or "custom").strip() or "custom",
                tags=_clean_tags(tags),
                status="active",
                created_by_user_id=_to_uuid(created_by_user_id),
            )
            session.add(skill)
            session.flush()
            latest: ProjectSkillVersion | None = None
            if content is not None:
                version_value = self._version_value(version, 1)
                latest = self._new_version(
                    session,
                    skill=skill,
                    version_seq=1,
                    version=version_value,
                    content=str(content or ""),
                    changelog=changelog,
                    created_by_user_id=created_by_user_id,
                )
                skill.latest_version_id = latest.id
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("skill could not be created") from exc
            return self._skill_dict(skill, latest=latest)

    def get_skill(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        skill_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            skill = self._get_skill(session, organization_id, project_id, skill_id)
            if skill is None:
                return None
            versions = session.scalars(
                select(ProjectSkillVersion)
                .where(ProjectSkillVersion.project_skill_id == skill.id)
                .order_by(ProjectSkillVersion.version_seq.desc())
            ).all()
            installations = session.scalars(
                select(ProjectSkillInstallation)
                .where(ProjectSkillInstallation.project_skill_id == skill.id)
                .order_by(ProjectSkillInstallation.updated_at.desc())
            ).all()
            latest = next((version for version in versions if version.id == skill.latest_version_id), None)
            return {
                **self._skill_dict(skill, latest=latest),
                "versions": [self._version_dict(version) for version in versions],
                "installations": [self._installation_dict(item) for item in installations],
            }

    def update_skill(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        skill_id: str | uuid.UUID,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        allowed = {"name", "summary", "category", "tags", "status"}
        unexpected = set(updates) - allowed
        if unexpected:
            raise ValueError(f"unsupported skill fields: {sorted(unexpected)}")
        with self._lock, self._sessions() as session:
            skill = self._get_skill(session, organization_id, project_id, skill_id)
            if skill is None:
                return None
            if "name" in updates:
                name = str(updates["name"] or "").strip()
                if not name:
                    raise ValueError("name is required")
                skill.name = name
            if "summary" in updates:
                skill.summary = str(updates["summary"] or "").strip()
            if "category" in updates:
                skill.category = str(updates["category"] or "custom").strip() or "custom"
            if "tags" in updates:
                skill.tags = _clean_tags(updates["tags"])
            if "status" in updates:
                status_value = str(updates["status"] or "").strip()
                if status_value not in SKILL_STATUSES:
                    raise ValueError("invalid skill status")
                skill.status = status_value
            session.commit()
            latest = (
                session.get(ProjectSkillVersion, skill.latest_version_id)
                if skill.latest_version_id
                else None
            )
            return self._skill_dict(skill, latest=latest)

    def add_version(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        skill_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        content: str,
        version: str | None = None,
        changelog: str = "",
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            skill = self._get_skill(session, organization_id, project_id, skill_id)
            if skill is None:
                return None
            next_seq = int(
                session.scalar(
                    select(func.coalesce(func.max(ProjectSkillVersion.version_seq), 0)).where(
                        ProjectSkillVersion.project_skill_id == skill.id
                    )
                )
                or 0
            ) + 1
            version_value = self._version_value(version, next_seq)
            version_row = self._new_version(
                session,
                skill=skill,
                version_seq=next_seq,
                version=version_value,
                content=str(content or ""),
                changelog=changelog,
                created_by_user_id=created_by_user_id,
            )
            skill.latest_version_id = version_row.id
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("skill version could not be created") from exc
            return self._version_dict(version_row)

    def install_skill(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        skill_id: str | uuid.UUID,
        agent_public_id: str,
        installed_by_user_id: str | uuid.UUID,
        version_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any] | None:
        organization_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        with self._lock, self._sessions() as session:
            skill = self._get_skill(session, organization_uuid, project_uuid, skill_id)
            if skill is None:
                return None
            agent = session.scalar(
                select(AgentDefinition).where(
                    AgentDefinition.organization_id == organization_uuid,
                    AgentDefinition.project_id == project_uuid,
                    AgentDefinition.public_id == str(agent_public_id or "").strip(),
                )
            )
            if agent is None:
                raise ValueError("project agent not found")
            version = None
            if version_id is not None:
                version = session.scalar(
                    select(ProjectSkillVersion).where(
                        ProjectSkillVersion.id == _to_uuid(version_id),
                        ProjectSkillVersion.project_skill_id == skill.id,
                    )
                )
                if version is None:
                    raise ValueError("skill version not found")
            elif skill.latest_version_id is not None:
                version = session.get(ProjectSkillVersion, skill.latest_version_id)
            if version is None:
                raise ValueError("skill has no version to install")
            installation = session.scalar(
                select(ProjectSkillInstallation).where(
                    ProjectSkillInstallation.project_skill_id == skill.id,
                    ProjectSkillInstallation.agent_definition_id == agent.id,
                )
            )
            if installation is None:
                installation = ProjectSkillInstallation(
                    organization_id=organization_uuid,
                    project_id=project_uuid,
                    project_skill_id=skill.id,
                    skill_version_id=version.id,
                    agent_definition_id=agent.id,
                    agent_public_id=agent.public_id,
                    state="installed",
                    installed_by_user_id=_to_uuid(installed_by_user_id),
                )
                session.add(installation)
            else:
                installation.skill_version_id = version.id
                installation.agent_public_id = agent.public_id
                installation.state = "installed"
                installation.installed_by_user_id = _to_uuid(installed_by_user_id)
                installation.updated_at = _now()
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("skill could not be installed") from exc
            return self._installation_dict(installation)

    def uninstall_skill(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        skill_id: str | uuid.UUID,
        agent_public_id: str,
    ) -> bool:
        with self._lock, self._sessions() as session:
            skill = self._get_skill(session, organization_id, project_id, skill_id)
            if skill is None:
                return False
            installation = session.scalar(
                select(ProjectSkillInstallation).where(
                    ProjectSkillInstallation.project_skill_id == skill.id,
                    ProjectSkillInstallation.agent_public_id == str(agent_public_id or "").strip(),
                )
            )
            if installation is None:
                return False
            session.delete(installation)
            session.commit()
            return True

    def _get_skill(
        self,
        session,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        skill_id: str | uuid.UUID,
    ) -> ProjectSkill | None:
        return session.scalar(
            select(ProjectSkill).where(
                ProjectSkill.organization_id == _to_uuid(organization_id),
                ProjectSkill.project_id == _to_uuid(project_id),
                ProjectSkill.id == _to_uuid(skill_id),
                ProjectSkill.status == "active",
            )
        )

    def _new_version(
        self,
        session,
        *,
        skill: ProjectSkill,
        version_seq: int,
        version: str,
        content: str,
        changelog: str,
        created_by_user_id: str | uuid.UUID,
    ) -> ProjectSkillVersion:
        row = ProjectSkillVersion(
            organization_id=skill.organization_id,
            project_id=skill.project_id,
            project_skill_id=skill.id,
            version_seq=version_seq,
            version=version,
            package_type="md",
            content=content,
            content_sha256=_checksum(content),
            frontmatter={},
            changelog=str(changelog or ""),
            created_by_user_id=_to_uuid(created_by_user_id),
        )
        session.add(row)
        session.flush()
        return row

    def _version_value(self, requested: str | None, seq: int) -> str:
        value = str(requested or "").strip()
        if not value:
            return "0.1.0" if seq == 1 else f"0.1.{seq - 1}"
        if not VERSION_RE.fullmatch(value):
            raise ValueError("version is invalid")
        return value

    def _unique_slug(
        self,
        session,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        requested: str,
    ) -> str:
        candidate = requested
        suffix = 2
        while session.scalar(
            select(ProjectSkill.id).where(
                ProjectSkill.organization_id == organization_id,
                ProjectSkill.project_id == project_id,
                ProjectSkill.slug == candidate,
            )
        ) is not None:
            candidate = f"{requested}-{suffix}"
            suffix += 1
        return candidate

    def _skill_dict(
        self,
        skill: ProjectSkill,
        *,
        latest: ProjectSkillVersion | None,
    ) -> dict[str, Any]:
        return {
            "id": str(skill.id),
            "organization_id": str(skill.organization_id),
            "project_id": str(skill.project_id),
            "slug": skill.slug,
            "name": skill.name,
            "summary": skill.summary,
            "category": skill.category,
            "tags": list(skill.tags or []),
            "status": skill.status,
            "latest_version_id": str(skill.latest_version_id) if skill.latest_version_id else None,
            "latest_version": self._version_dict(latest) if latest is not None else None,
            "created_by_user_id": str(skill.created_by_user_id),
            "created_at": _iso(skill.created_at),
            "updated_at": _iso(skill.updated_at),
        }

    def _version_dict(self, version: ProjectSkillVersion) -> dict[str, Any]:
        return {
            "id": str(version.id),
            "project_skill_id": str(version.project_skill_id),
            "version_seq": version.version_seq,
            "version": version.version,
            "package_type": version.package_type,
            "content": version.content,
            "content_sha256": version.content_sha256,
            "frontmatter": dict(version.frontmatter or {}),
            "changelog": version.changelog,
            "created_by_user_id": str(version.created_by_user_id),
            "created_at": _iso(version.created_at),
        }

    def _installation_dict(self, installation: ProjectSkillInstallation) -> dict[str, Any]:
        return {
            "id": str(installation.id),
            "project_skill_id": str(installation.project_skill_id),
            "skill_version_id": (
                str(installation.skill_version_id) if installation.skill_version_id else None
            ),
            "agent_definition_id": str(installation.agent_definition_id),
            "agent_public_id": installation.agent_public_id,
            "state": installation.state,
            "installed_by_user_id": (
                str(installation.installed_by_user_id)
                if installation.installed_by_user_id
                else None
            ),
            "installed_at": _iso(installation.installed_at),
            "updated_at": _iso(installation.updated_at),
        }
