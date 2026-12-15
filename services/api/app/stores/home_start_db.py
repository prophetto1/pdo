"""SQLAlchemy-backed store for the home start surface."""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Uuid, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, mapped_column, relationship, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.product_routes import organization_project_session_url
from app.stores.home_start import (
    _conversation_title,
    _filter_cloud_repositories,
)
from app.stores.rules_db import Base


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


_REPOSITORY_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,159}$")


def _to_uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _normalize_provider(provider: str | None) -> str:
    return str(provider or "github").strip().lower() or "github"


def _valid_repository_path(value: str) -> bool:
    if not _REPOSITORY_PATH_RE.fullmatch(value):
        return False
    return not any(marker in value for marker in ("..", "\\", "://", "@{"))


def _valid_branch_name(value: str) -> bool:
    if not value or not _BRANCH_NAME_RE.fullmatch(value):
        return False
    if value in {".", ".."}:
        return False
    if value.startswith(("/", ".")) or value.endswith(("/", ".", ".lock")):
        return False
    return not any(marker in value for marker in ("..", "@{", "\\", "~", "^", ":", "?", "*", "[", " "))


class HomeRepository(Base):
    __tablename__ = "home_repositories"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "repository_id",
            name="uq_home_repositories_workspace_repository_id",
        ),
        Index("ix_home_repositories_full_name", "full_name"),
        Index(
            "ix_home_repositories_workspace_provider_full_name",
            "organization_id",
            "git_provider",
            "full_name",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    repository_id: Mapped[str] = mapped_column(String(240), nullable=False)
    full_name: Mapped[str] = mapped_column(String(240), nullable=False)
    git_provider: Mapped[str] = mapped_column(String(40), nullable=False, default="github")
    is_public: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    main_branch: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)

    branches: Mapped[list["HomeRepositoryBranch"]] = relationship(
        back_populates="repository",
        cascade="all, delete-orphan",
        order_by="HomeRepositoryBranch.name",
    )


class HomeRepositoryBranch(Base):
    __tablename__ = "home_repository_branches"
    __table_args__ = (
        Index("ix_home_repository_branches_repository_id", "repository_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[int] = mapped_column(
        ForeignKey("home_repositories.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    commit_sha: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    protected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_push_date: Mapped[str | None] = mapped_column(String(40), nullable=True)

    repository: Mapped[HomeRepository] = relationship(back_populates="branches")


class HomeConversation(Base):
    __tablename__ = "home_conversations"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "uid",
            name="uq_home_conversations_workspace_uid",
        ),
        Index("ix_home_conversations_updated_at", "updated_at"),
        Index("ix_home_conversations_workspace_updated_at", "organization_id", "updated_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    uid: Mapped[str] = mapped_column(String(36), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    selected_repository: Mapped[str | None] = mapped_column(String(240), nullable=True)
    selected_branch: Mapped[str | None] = mapped_column(String(160), nullable=True)
    git_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ready")
    url: Mapped[str] = mapped_column(String(260), nullable=False)
    suggested_task_json: Mapped[str] = mapped_column(Text, nullable=False, default="")
    initial_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)


class HomeSuggestedTask(Base):
    __tablename__ = "home_suggested_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    uid: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    repo: Mapped[str | None] = mapped_column(String(240), nullable=True)
    git_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    task_type: Mapped[str] = mapped_column(String(60), nullable=False, default="manual")
    issue_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)


class SqlAlchemyHomeStartStore:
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

    def list_repositories(
        self,
        organization_id: str | uuid.UUID,
        query: str | None = None,
        provider: str | None = "github",
    ) -> dict:
        if _normalize_provider(provider) == "local":
            return {"items": [], "next_page_id": None}
        workspace_uuid = _to_uuid(organization_id)
        with self._lock, self._sessions() as session:
            stmt = (
                select(HomeRepository)
                .where(HomeRepository.organization_id == workspace_uuid)
                .order_by(HomeRepository.updated_at.desc())
            )
            repositories = session.scalars(stmt).all()
            items = [self._repository_dict(repository) for repository in repositories]
            items = _filter_cloud_repositories(items, provider=provider)
            if query:
                needle = query.strip().lower()
                items = [
                    item
                    for item in items
                    if needle in str(item.get("full_name", "")).lower()
                ]
            return {
                "items": items,
                "next_page_id": None,
            }

    def list_branches(
        self,
        organization_id: str | uuid.UUID,
        repository: str,
        provider: str | None = "github",
    ) -> dict:
        workspace_uuid = _to_uuid(organization_id)
        provider_name = _normalize_provider(provider)
        if provider_name == "local":
            return {"items": [], "next_page_id": None}
        with self._lock, self._sessions() as session:
            repo = session.scalar(
                select(HomeRepository).where(
                    HomeRepository.organization_id == workspace_uuid,
                    HomeRepository.full_name == repository,
                    HomeRepository.git_provider == provider_name,
                )
            )
            if repo is None:
                return {"items": [], "next_page_id": None}
            branches = session.scalars(
                select(HomeRepositoryBranch)
                .where(HomeRepositoryBranch.repository_id == repo.id)
                .order_by(HomeRepositoryBranch.name)
            ).all()
            return {
                "items": [self._branch_dict(branch) for branch in branches],
                "next_page_id": None,
            }

    def list_suggested_tasks(self) -> dict:
        with self._lock, self._sessions() as session:
            tasks = session.scalars(select(HomeSuggestedTask).order_by(HomeSuggestedTask.id)).all()
            return {
                "items": [self._suggested_task_dict(task) for task in tasks],
                "next_page_id": None,
            }

    def list_recent_conversations(self, limit: int = 10) -> dict:
        with self._lock, self._sessions() as session:
            conversations = session.scalars(
                select(HomeConversation)
                .order_by(HomeConversation.updated_at.desc())
                .limit(limit)
            ).all()
            return {
                "items": [self._conversation_dict(conversation) for conversation in conversations],
                "next_page_id": None,
            }

    def get_conversation(
        self,
        organization_id: str | uuid.UUID,
        conversation_id: str,
    ) -> dict | None:
        workspace_uuid = _to_uuid(organization_id)
        needle = str(conversation_id or "").strip()
        if not needle:
            return None
        with self._lock, self._sessions() as session:
            conversation = session.scalar(
                select(HomeConversation).where(
                    HomeConversation.organization_id == workspace_uuid,
                    HomeConversation.uid == needle,
                )
            )
            return (
                self._conversation_dict(conversation) if conversation is not None else None
            )

    def get_conversations(
        self,
        organization_id: str | uuid.UUID,
        conversation_ids: list[str],
    ) -> dict[str, dict]:
        workspace_uuid = _to_uuid(organization_id)
        needles = [
            conversation_id
            for conversation_id in dict.fromkeys(
                str(conversation_id or "").strip()
                for conversation_id in conversation_ids
            )
            if conversation_id
        ]
        if not needles:
            return {}
        with self._lock, self._sessions() as session:
            conversations = session.scalars(
                select(HomeConversation).where(
                    HomeConversation.organization_id == workspace_uuid,
                    HomeConversation.uid.in_(needles),
                )
            ).all()
            return {
                conversation.uid: self._conversation_dict(conversation)
                for conversation in conversations
            }

    def update_conversation_title(
        self,
        organization_id: str | uuid.UUID,
        conversation_id: str,
        title: str,
    ) -> dict | None:
        cleaned = str(title or "").strip()[:160]
        if not cleaned:
            return None
        now = _now_iso()
        workspace_uuid = _to_uuid(organization_id)
        needle = str(conversation_id or "").strip()
        with self._lock, self._sessions() as session:
            conversation = session.scalar(
                select(HomeConversation).where(
                    HomeConversation.organization_id == workspace_uuid,
                    HomeConversation.uid == needle,
                )
            )
            if conversation is None:
                return None
            conversation.title = cleaned
            conversation.updated_at = now
            session.commit()
            return self._conversation_dict(conversation)

    def create_conversation(
        self,
        *,
        identity_store,
        message_store=None,
        organization_id: str,
        organization_public_id: str,
        user_id: str,
        repository: dict | None = None,
        initial_message: str | None = None,
        project_id: str | None = None,
        suggested_task: dict | None = None,
    ) -> dict:
        now = _now_iso()
        repository = self._normalize_repository_selection(organization_id, repository)
        selected_repository = (repository or {}).get("name")
        selected_branch = (repository or {}).get("branch")
        git_provider = (repository or {}).get("gitProvider") or (repository or {}).get("git_provider")
        title = _conversation_title(selected_repository, initial_message, suggested_task)
        chat_session = identity_store.create_chat_session(
            organization_id=organization_id,
            created_by_user_id=user_id,
            project_id=project_id,
            title=title,
            mode="scratch",
        )
        if initial_message:
            if message_store is None:
                raise ValueError("message_store is required when initial_message is provided")
            message_store.add(
                chat_session["id"],
                "user",
                initial_message.strip(),
                channel="general",
            )
        session_hash = chat_session["session_hash"]
        project = identity_store.get_project(
            organization_id=organization_id,
            project_id=chat_session["project_id"],
        )
        if project is None:
            raise RuntimeError("created conversation has no active project")
        project_public_id = project["project_public_id"]
        with self._lock, self._sessions() as session:
            conversation = HomeConversation(
                organization_id=_to_uuid(organization_id),
                uid=session_hash,
                title=title,
                selected_repository=selected_repository,
                selected_branch=selected_branch,
                git_provider=git_provider,
                status="ready",
                url=organization_project_session_url(
                    session_hash,
                    organization_public_id,
                    project_public_id,
                ),
                suggested_task_json=json.dumps(suggested_task or {}),
                initial_message=initial_message or "",
                created_at=now,
                updated_at=now,
            )
            session.add(conversation)
            session.commit()
            result = self._conversation_dict(conversation)
            result["project_id"] = project_public_id
        return result

    def _normalize_repository_selection(
        self,
        organization_id: str | uuid.UUID,
        repository: dict | None,
    ) -> dict | None:
        if repository is None:
            return None
        workspace_uuid = _to_uuid(organization_id)
        selected_repository = str(repository.get("name") or "").strip()
        selected_branch = str(repository.get("branch") or "").strip()
        git_provider = _normalize_provider(
            repository.get("gitProvider") or repository.get("git_provider")
        )
        if git_provider == "local":
            raise ValueError("local repositories require the operator attachment endpoint")
        if not _valid_repository_path(selected_repository):
            raise ValueError("repository path must be owner/repo")
        if selected_branch and not _valid_branch_name(selected_branch):
            raise ValueError("branch name is invalid")

        with self._lock, self._sessions() as session:
            catalog_repository = session.scalar(
                select(HomeRepository).where(
                    HomeRepository.organization_id == workspace_uuid,
                    HomeRepository.full_name == selected_repository,
                    HomeRepository.git_provider == git_provider,
                )
            )
            if catalog_repository is None:
                if not selected_branch:
                    raise ValueError("branch is required for manual repository launch")
                return {
                    "name": selected_repository,
                    "branch": selected_branch,
                    "gitProvider": git_provider,
                }

            branches = session.scalars(
                select(HomeRepositoryBranch).where(
                    HomeRepositoryBranch.repository_id == catalog_repository.id
                )
            ).all()
            branch_names = {branch.name for branch in branches}
            if selected_branch:
                if branch_names and selected_branch not in branch_names:
                    raise ValueError("branch not found in repository catalog")
            else:
                selected_branch = catalog_repository.main_branch or next(iter(branch_names), "")
            if not selected_branch:
                raise ValueError("branch is required for repository launch")
            if not _valid_branch_name(selected_branch):
                raise ValueError("branch name is invalid")
            return {
                "name": selected_repository,
                "branch": selected_branch,
                "gitProvider": git_provider,
            }

    def _repository_dict(self, repository: HomeRepository) -> dict[str, Any]:
        return {
            "id": repository.repository_id,
            "full_name": repository.full_name,
            "git_provider": repository.git_provider,
            "is_public": repository.is_public,
            "main_branch": repository.main_branch,
        }

    def _branch_dict(self, branch: HomeRepositoryBranch) -> dict[str, Any]:
        return {
            "name": branch.name,
            "commit_sha": branch.commit_sha,
            "protected": branch.protected,
            "last_push_date": branch.last_push_date,
        }

    def _suggested_task_dict(self, task: HomeSuggestedTask) -> dict[str, Any]:
        return {
            "id": task.uid,
            "title": task.title,
            "repo": task.repo,
            "git_provider": task.git_provider,
            "task_type": task.task_type,
            "issue_number": task.issue_number,
        }

    def _conversation_dict(self, conversation: HomeConversation) -> dict[str, Any]:
        selected_repository = conversation.selected_repository
        if (
            conversation.git_provider == "local"
            and selected_repository
            and not selected_repository.startswith("prep_")
        ):
            # Legacy local rows may contain host paths. Never expose those through
            # ordinary conversation APIs; canonical rooms carry an opaque prep_ id.
            selected_repository = None
        return {
            "id": conversation.uid,
            "title": conversation.title,
            "selected_repository": selected_repository,
            "selected_branch": conversation.selected_branch,
            "git_provider": conversation.git_provider,
            "status": conversation.status,
            "url": conversation.url,
            "created_at": conversation.created_at,
            "updated_at": conversation.updated_at,
        }
