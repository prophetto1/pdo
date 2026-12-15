"""Project-scoped issue boards, issues, and comments backed by PostgreSQL.

Adapted from OpenAgents' issue model and router behavior at
https://github.com/openagents-org/openagents/tree/4d8890c382ae0951ee29090ace8d292232099a3c
(Apache-2.0). PDO owns the schema, tenancy, and authorization surface.
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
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


ISSUE_STATUSES = ("open", "in_progress", "paused", "closed")
DEFAULT_BOARD_NAME = "Team issues"


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _to_uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _clean_title(value: str) -> str:
    title = str(value or "").strip()
    if not title:
        raise ValueError("title is required")
    return title


def _clean_labels(values: list[str] | tuple[str, ...] | None) -> list[str]:
    result: list[str] = []
    for value in values or []:
        label = str(value or "").strip()
        if label and label not in result:
            result.append(label)
    return result


class ProjectIssueBoard(Base):
    __tablename__ = "project_issue_boards"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_issue_boards_organization_project",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "name",
            name="uq_project_issue_boards_organization_project_name",
        ),
        Index(
            "ix_project_issue_boards_project_created",
            "organization_id",
            "project_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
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


class ProjectIssue(Base):
    __tablename__ = "project_issues"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_issues_organization_project",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "number",
            name="uq_project_issues_organization_project_number",
        ),
        CheckConstraint(
            "status IN ('open', 'in_progress', 'paused', 'closed')",
            name="ck_project_issues_status",
        ),
        Index(
            "ix_project_issues_project_status_updated",
            "organization_id",
            "project_id",
            "status",
            "updated_at",
        ),
        Index(
            "ix_project_issues_project_assignee",
            "organization_id",
            "project_id",
            "assignee_user_id",
        ),
        Index("ix_project_issues_board", "board_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    board_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("project_issue_boards.id", ondelete="SET NULL"),
        nullable=True,
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    assignee_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    due_date: Mapped[date | None] = mapped_column(Date(), nullable=True)
    labels: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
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


class ProjectIssueComment(Base):
    __tablename__ = "project_issue_comments"
    __table_args__ = (
        Index(
            "ix_project_issue_comments_issue_created",
            "issue_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    issue_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("project_issues.id", ondelete="CASCADE"),
        nullable=False,
    )
    author_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class SqlAlchemyIssueStore:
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

    def list_boards(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
    ) -> list[dict[str, Any]]:
        organization_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        with self._sessions() as session:
            default_count = session.scalar(
                select(func.count(ProjectIssue.id)).where(
                    ProjectIssue.organization_id == organization_uuid,
                    ProjectIssue.project_id == project_uuid,
                    ProjectIssue.board_id.is_(None),
                )
            )
            rows = session.execute(
                select(
                    ProjectIssueBoard,
                    func.count(ProjectIssue.id).label("issue_count"),
                )
                .outerjoin(ProjectIssue, ProjectIssue.board_id == ProjectIssueBoard.id)
                .where(
                    ProjectIssueBoard.organization_id == organization_uuid,
                    ProjectIssueBoard.project_id == project_uuid,
                )
                .group_by(ProjectIssueBoard.id)
                .order_by(ProjectIssueBoard.created_at.asc())
            ).all()
            return [
                {
                    "id": None,
                    "name": DEFAULT_BOARD_NAME,
                    "is_default": True,
                    "issue_count": int(default_count or 0),
                },
                *[
                    self._board_dict(board, issue_count=int(issue_count or 0))
                    for board, issue_count in rows
                ],
            ]

    def create_board(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        name: str,
    ) -> dict[str, Any]:
        board_name = str(name or "").strip()
        if not board_name:
            raise ValueError("board name is required")
        board = ProjectIssueBoard(
            organization_id=_to_uuid(organization_id),
            project_id=_to_uuid(project_id),
            created_by_user_id=_to_uuid(created_by_user_id),
            name=board_name,
        )
        with self._lock, self._sessions() as session:
            try:
                session.add(board)
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("a board with that name already exists") from exc
            return self._board_dict(board, issue_count=0)

    def rename_board(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        board_id: str | uuid.UUID,
        name: str,
    ) -> dict[str, Any] | None:
        board_name = str(name or "").strip()
        if not board_name:
            raise ValueError("board name is required")
        with self._lock, self._sessions() as session:
            board = self._get_board(session, organization_id, project_id, board_id)
            if board is None:
                return None
            board.name = board_name
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("a board with that name already exists") from exc
            count = session.scalar(
                select(func.count(ProjectIssue.id)).where(ProjectIssue.board_id == board.id)
            )
            return self._board_dict(board, issue_count=int(count or 0))

    def delete_board(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        board_id: str | uuid.UUID,
    ) -> bool:
        with self._lock, self._sessions() as session:
            board = self._get_board(session, organization_id, project_id, board_id)
            if board is None:
                return False
            session.execute(
                ProjectIssue.__table__.update()
                .where(ProjectIssue.board_id == board.id)
                .values(board_id=None)
            )
            session.delete(board)
            session.commit()
            return True

    def create_issue(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        title: str,
        description: str = "",
        status: str = "open",
        assignee_user_id: str | uuid.UUID | None = None,
        due_date: date | None = None,
        board_id: str | uuid.UUID | None = None,
        labels: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        if status not in ISSUE_STATUSES:
            raise ValueError("invalid issue status")
        organization_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        with self._lock, self._sessions() as session:
            board_uuid = None
            if board_id is not None:
                board = self._get_board(session, organization_uuid, project_uuid, board_id)
                if board is None:
                    raise ValueError("board not found")
                board_uuid = board.id
            number = self._next_number(session, organization_uuid, project_uuid)
            issue = ProjectIssue(
                organization_id=organization_uuid,
                project_id=project_uuid,
                board_id=board_uuid,
                number=number,
                title=_clean_title(title),
                description=str(description or ""),
                status=status,
                assignee_user_id=_to_uuid(assignee_user_id) if assignee_user_id else None,
                due_date=due_date,
                labels=_clean_labels(labels),
                created_by_user_id=_to_uuid(created_by_user_id),
            )
            try:
                session.add(issue)
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise ValueError("issue could not be created") from exc
            return self._issue_dict(issue)

    def list_issues(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        status: str | None = None,
        assignee_user_id: str | uuid.UUID | None = None,
        board_id: str | uuid.UUID | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        if status is not None and status not in ISSUE_STATUSES:
            raise ValueError("invalid issue status")
        query = select(ProjectIssue).where(
            ProjectIssue.organization_id == _to_uuid(organization_id),
            ProjectIssue.project_id == _to_uuid(project_id),
        )
        if status is not None:
            query = query.where(ProjectIssue.status == status)
        if assignee_user_id is not None:
            query = query.where(ProjectIssue.assignee_user_id == _to_uuid(assignee_user_id))
        if board_id is not None:
            if board_id == "team":
                query = query.where(ProjectIssue.board_id.is_(None))
            else:
                query = query.where(ProjectIssue.board_id == _to_uuid(board_id))
        needle = str(search or "").strip()
        if needle:
            pattern = f"%{needle}%"
            query = query.where(
                or_(
                    ProjectIssue.title.ilike(pattern),
                    ProjectIssue.description.ilike(pattern),
                )
            )
        query = query.order_by(ProjectIssue.updated_at.desc(), ProjectIssue.created_at.desc())
        query = query.limit(max(1, min(limit, 200))).offset(max(0, offset))
        with self._sessions() as session:
            return [self._issue_dict(issue) for issue in session.scalars(query).all()]

    def get_issue(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        issue_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            issue = self._get_issue(session, organization_id, project_id, issue_id)
            if issue is None:
                return None
            comments = session.scalars(
                select(ProjectIssueComment)
                .where(ProjectIssueComment.issue_id == issue.id)
                .order_by(ProjectIssueComment.created_at.asc())
            ).all()
            return {
                "issue": self._issue_dict(issue),
                "comments": [self._comment_dict(comment) for comment in comments],
            }

    def update_issue(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        issue_id: str | uuid.UUID,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        allowed = {"title", "description", "status", "assignee_user_id", "due_date", "board_id", "labels"}
        unexpected = set(updates) - allowed
        if unexpected:
            raise ValueError(f"unsupported issue fields: {sorted(unexpected)}")
        with self._lock, self._sessions() as session:
            issue = self._get_issue(session, organization_id, project_id, issue_id)
            if issue is None:
                return None
            if "title" in updates:
                issue.title = _clean_title(updates["title"])
            if "description" in updates:
                issue.description = str(updates["description"] or "")
            if "status" in updates:
                status = updates["status"]
                if status not in ISSUE_STATUSES:
                    raise ValueError("invalid issue status")
                issue.status = status
            if "assignee_user_id" in updates:
                value = updates["assignee_user_id"]
                issue.assignee_user_id = _to_uuid(value) if value else None
            if "due_date" in updates:
                issue.due_date = updates["due_date"]
            if "board_id" in updates:
                value = updates["board_id"]
                if value is None:
                    issue.board_id = None
                else:
                    board = self._get_board(session, organization_id, project_id, value)
                    if board is None:
                        raise ValueError("board not found")
                    issue.board_id = board.id
            if "labels" in updates:
                issue.labels = _clean_labels(updates["labels"])
            session.commit()
            return self._issue_dict(issue)

    def add_comment(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        issue_id: str | uuid.UUID,
        author_user_id: str | uuid.UUID,
        content: str,
    ) -> dict[str, Any] | None:
        text = str(content or "").strip()
        if not text:
            raise ValueError("comment content is required")
        with self._lock, self._sessions() as session:
            issue = self._get_issue(session, organization_id, project_id, issue_id)
            if issue is None:
                return None
            comment = ProjectIssueComment(
                issue_id=issue.id,
                author_user_id=_to_uuid(author_user_id),
                content=text,
            )
            issue.updated_at = _now()
            session.add(comment)
            session.commit()
            return self._comment_dict(comment)

    def _get_board(
        self,
        session,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        board_id: str | uuid.UUID,
    ) -> ProjectIssueBoard | None:
        return session.scalar(
            select(ProjectIssueBoard).where(
                ProjectIssueBoard.organization_id == _to_uuid(organization_id),
                ProjectIssueBoard.project_id == _to_uuid(project_id),
                ProjectIssueBoard.id == _to_uuid(board_id),
            )
        )

    def _get_issue(
        self,
        session,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        issue_id: str | uuid.UUID,
    ) -> ProjectIssue | None:
        return session.scalar(
            select(ProjectIssue).where(
                ProjectIssue.organization_id == _to_uuid(organization_id),
                ProjectIssue.project_id == _to_uuid(project_id),
                ProjectIssue.id == _to_uuid(issue_id),
            )
        )

    def _next_number(
        self,
        session,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
    ) -> int:
        current = session.scalar(
            select(func.coalesce(func.max(ProjectIssue.number), 0)).where(
                ProjectIssue.organization_id == organization_id,
                ProjectIssue.project_id == project_id,
            )
        )
        return int(current or 0) + 1

    def _board_dict(self, board: ProjectIssueBoard, *, issue_count: int) -> dict[str, Any]:
        return {
            "id": str(board.id),
            "name": board.name,
            "is_default": False,
            "issue_count": issue_count,
            "created_at": _iso(board.created_at),
            "updated_at": _iso(board.updated_at),
        }

    def _issue_dict(self, issue: ProjectIssue) -> dict[str, Any]:
        return {
            "id": str(issue.id),
            "organization_id": str(issue.organization_id),
            "project_id": str(issue.project_id),
            "board_id": str(issue.board_id) if issue.board_id else None,
            "number": issue.number,
            "title": issue.title,
            "description": issue.description,
            "status": issue.status,
            "assignee_user_id": str(issue.assignee_user_id) if issue.assignee_user_id else None,
            "due_date": issue.due_date.isoformat() if issue.due_date else None,
            "labels": list(issue.labels or []),
            "created_by_user_id": str(issue.created_by_user_id),
            "created_at": _iso(issue.created_at),
            "updated_at": _iso(issue.updated_at),
        }

    def _comment_dict(self, comment: ProjectIssueComment) -> dict[str, Any]:
        return {
            "id": str(comment.id),
            "issue_id": str(comment.issue_id),
            "author_user_id": str(comment.author_user_id),
            "content": comment.content,
            "created_at": _iso(comment.created_at),
        }
