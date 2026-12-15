"""Postgres-backed local repository catalog and immutable room attachments."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import socket
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    and_,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.local_directory_identity import (
    LocalDirectoryIdentityError,
    directory_object_identity,
    resolve_stable_local_directory,
)
from app.pdo_repository import (
    REPOSITORY_SCHEMA_VERSION,
    PdoRepositoryError,
    ensure_pdo_repository,
    inspect_pdo_repository,
    read_pdo_repository_identity,
)
from app.pdo_chat_bundles import PdoChatBundleWriter
from app.product_routes import organization_project_session_url
from app.stores.base import Base
from app.stores.home_start_db import HomeConversation
from app.stores.identity_db import ChatSession, Organization, Project, ProjectMembership
from app.stores.session_chats_db import ProjectSession, ProjectSessionChat, main_chat_hash


_BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,159}$")
_HOST_KEY_RE = re.compile(r"[^a-z0-9._-]+")
_LIVE_LIFECYCLE_CLAIM_STATES = (
    "pending",
    "executing",
    "failed_recoverable",
)
_LIFECYCLE_LEASE_SECONDS = 45


class ConversationRuntimeActiveError(RuntimeError):
    """A conversation cannot change projects while a runtime lease is active."""


class ProjectRepositoryConflictError(ValueError):
    """A project cannot be rebound to a different canonical repository."""


class SessionChatProjectOwnershipError(RuntimeError):
    """A child chat cannot move independently of its parent project session."""


class RepositoryAttachmentCommitError(RuntimeError):
    """The database rejected attachment state after filesystem initialization."""


class ProjectFolderLifecycleClaimBusyError(RuntimeError):
    """Another executor currently owns the durable folder lifecycle claim."""

def _now() -> datetime:
    return datetime.now(UTC)


def _now_iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat().replace("+00:00", "Z")


def _to_uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _opaque_segment(length: int) -> str:
    segment = ""
    while len(segment) < length:
        segment += secrets.token_urlsafe(length).replace("-", "").replace("_", "")
    return segment[:length]


def _new_session_hash() -> str:
    return _opaque_segment(24)


def _valid_branch_name(value: str) -> bool:
    if not value or not _BRANCH_NAME_RE.fullmatch(value):
        return False
    if value in {".", ".."}:
        return False
    if value.startswith(("/", ".")) or value.endswith(("/", ".", ".lock")):
        return False
    return not any(
        marker in value
        for marker in ("..", "@{", "\\", "~", "^", ":", "?", "*", "[", " ")
    )


def _local_git_directory(repository_path: Path) -> Path | None:
    marker = repository_path / ".git"
    if marker.is_dir():
        return marker
    if not marker.is_file():
        return None
    try:
        prefix, raw_path = marker.read_text(encoding="utf-8").strip().split(":", 1)
    except (OSError, ValueError):
        return None
    if prefix.strip().lower() != "gitdir":
        return None
    git_directory = Path(raw_path.strip())
    if not git_directory.is_absolute():
        git_directory = repository_path / git_directory
    try:
        resolved = git_directory.resolve(strict=True)
    except OSError:
        return None
    return resolved if resolved.is_dir() else None


def _resolve_local_working_folder(raw_path: str) -> Path:
    """Resolve an absolute host directory used as a room working folder.

    Git is optional. Plain project folders attach as-is; VCS metadata is filled
    only when a .git directory (or gitfile) is present.
    """
    try:
        resolved = resolve_stable_local_directory(raw_path)
    except LocalDirectoryIdentityError as exc:
        raise ValueError(str(exc)) from exc
    if len(str(resolved)) > 1024:
        raise ValueError("working folder path is too long")
    return resolved


def _resolve_local_git_repository(raw_path: str) -> Path:
    """Backward-compatible alias: any existing host directory (Git optional)."""
    return _resolve_local_working_folder(raw_path)


def _vcs_kind_for_path(repository_path: Path) -> str:
    return "git" if _local_git_directory(repository_path) is not None else "none"


def _local_repository_key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _local_branch_name(repository_path: Path) -> str | None:
    git_directory = _local_git_directory(repository_path)
    if git_directory is None:
        return None
    try:
        head = (git_directory / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    prefix = "ref: refs/heads/"
    if head.startswith(prefix):
        branch = head[len(prefix):].strip()
        return branch if _valid_branch_name(branch) else None
    return "detached" if head else None


def _normalize_host_key(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    normalized = _HOST_KEY_RE.sub("-", raw).strip("-")[:160]
    if not normalized:
        raise ValueError("local runtime host key is unavailable")
    return normalized


def _default_host_key() -> str:
    return _normalize_host_key(
        os.environ.get("PDO_HOST_KEY") or socket.gethostname()
    )


def _root_fingerprint(host_key: str, repository_path: str | Path) -> str:
    canonical_key = _local_repository_key(repository_path)
    return hashlib.sha256(f"{host_key}\0{canonical_key}".encode("utf-8")).hexdigest()


def _provisional_repository_public_id(
    organization_id: uuid.UUID,
    root_fingerprint: str,
) -> str:
    return f"prep_{uuid.uuid5(organization_id, root_fingerprint).hex}"


def _new_repository_public_id() -> str:
    return f"prep_{uuid.uuid4().hex}"


def _new_project_public_id() -> str:
    return _opaque_segment(16).lower()


def _new_lifecycle_claim_public_id() -> str:
    return f"pflc_{uuid.uuid4().hex}"


def _new_lifecycle_lease_id() -> str:
    return f"pflcl_{uuid.uuid4().hex}"


class PlatformRepository(Base):
    __tablename__ = "platform_repositories"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending_validation', 'ready', 'missing', 'invalid', 'needs_review', 'disabled')",
            name="ck_platform_repositories_status",
        ),
        UniqueConstraint("public_id", name="uq_platform_repositories_public_id"),
        UniqueConstraint(
            "organization_id",
            "host_key",
            "root_fingerprint",
            name="uq_platform_repositories_workspace_host_root",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_platform_repositories_id_organization_id",
        ),
        Index(
            "ix_platform_repositories_workspace_host_status",
            "organization_id",
            "host_key",
            "status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(48), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    host_key: Mapped[str] = mapped_column(String(160), nullable=False)
    display_name: Mapped[str] = mapped_column(String(240), nullable=False)
    canonical_root: Mapped[str] = mapped_column(Text(), nullable=False)
    root_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    vcs_kind: Mapped[str] = mapped_column(String(24), nullable=False, default="git")
    default_branch: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ready")
    pdo_schema_version: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_validation_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class ProjectFolderLifecycleClaim(Base):
    """Durable recovery record for project creation before active binding exists."""

    __tablename__ = "project_folder_lifecycle_claims"
    __table_args__ = (
        CheckConstraint(
            "state IN ('pending', 'executing', 'failed_recoverable', 'active', 'cancelled')",
            name="ck_project_folder_lifecycle_claims_state",
        ),
        CheckConstraint(
            "operation IN ('create', 'adopt')",
            name="ck_project_folder_lifecycle_claims_operation",
        ),
        CheckConstraint(
            "(operation = 'create' AND source_pdo_organization_public_id IS NULL "
            "AND source_pdo_project_public_id IS NULL) OR "
            "(operation = 'adopt' AND source_pdo_organization_public_id IS NOT NULL "
            "AND source_pdo_project_public_id IS NOT NULL)",
            name="ck_project_folder_lifecycle_claims_source_identity",
        ),
        CheckConstraint(
            "(state = 'executing' AND lease_id IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (state <> 'executing' AND lease_id IS NULL AND lease_expires_at IS NULL)",
            name="ck_project_folder_lifecycle_claims_lease",
        ),
        UniqueConstraint(
            "public_id",
            name="uq_project_folder_lifecycle_claims_public_id",
        ),
        ForeignKeyConstraint(
            ["project_id", "organization_id"],
            ["projects.id", "projects.organization_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["repository_id", "organization_id"],
            ["platform_repositories.id", "platform_repositories.organization_id"],
            ondelete="RESTRICT",
        ),
        Index(
            "uq_project_folder_lifecycle_claims_live_repository",
            "organization_id",
            "repository_id",
            unique=True,
            postgresql_where=text(
                "state IN ('pending', 'executing', 'failed_recoverable')"
            ),
        ),
        Index(
            "uq_project_folder_lifecycle_claims_live_project",
            "organization_id",
            "project_id",
            unique=True,
            postgresql_where=text(
                "state IN ('pending', 'executing', 'failed_recoverable')"
            ),
        ),
        Index(
            "ix_project_folder_lifecycle_claims_state_updated",
            "state",
            "updated_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(48), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    claimed_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    operation: Mapped[str] = mapped_column(String(24), nullable=False)
    command_endpoint: Mapped[str] = mapped_column(String(200), nullable=False)
    root_object_identity: Mapped[str] = mapped_column(String(160), nullable=False)
    source_pdo_organization_public_id: Mapped[str | None] = mapped_column(
        String(80), nullable=True
    )
    source_pdo_project_public_id: Mapped[str | None] = mapped_column(
        String(80), nullable=True
    )
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    attempt_version: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    lease_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_now
    )


class ProjectRepositoryBinding(Base):
    __tablename__ = "project_repository_bindings"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "project_id",
            name="uq_project_repository_bindings_organization_project",
        ),
        UniqueConstraint(
            "organization_id",
            "project_id",
            "repository_id",
            name="uq_project_repository_bindings_scope_repository",
        ),
        UniqueConstraint(
            "organization_id",
            "repository_id",
            name="uq_project_repository_bindings_organization_repository",
        ),
        ForeignKeyConstraint(
            ["project_id", "organization_id"],
            ["projects.id", "projects.organization_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["repository_id", "organization_id"],
            ["platform_repositories.id", "platform_repositories.organization_id"],
            ondelete="RESTRICT",
        ),
        Index(
            "ix_project_repository_bindings_organization_repository",
            "organization_id",
            "repository_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    bound_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class RepositoryAttachment(Base):
    __tablename__ = "repository_attachments"
    __table_args__ = (
        CheckConstraint(
            "state IN ('active', 'detached', 'needs_review')",
            name="ck_repository_attachments_state",
        ),
        UniqueConstraint("public_id", name="uq_repository_attachments_public_id"),
        UniqueConstraint(
            "chat_session_id",
            name="uq_repository_attachments_chat_session_id",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            "repository_id",
            "chat_session_id",
            name="uq_repository_attachments_id_workspace_repository_chat",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            "project_id",
            "repository_id",
            "chat_session_id",
            name="uq_repository_attachments_full_project_scope",
        ),
        ForeignKeyConstraint(
            ["repository_id", "organization_id"],
            ["platform_repositories.id", "platform_repositories.organization_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["chat_session_id", "organization_id", "project_id"],
            [
                "chat_sessions.id",
                "chat_sessions.organization_id",
                "chat_sessions.project_id",
            ],
            name="fk_repository_attachments_chat_project_scope",
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["project_id", "organization_id"],
            ["projects.id", "projects.organization_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "repository_id"],
            [
                "project_repository_bindings.organization_id",
                "project_repository_bindings.project_id",
                "project_repository_bindings.repository_id",
            ],
            name="fk_repository_attachments_project_repository_binding",
            deferrable=True,
            initially="DEFERRED",
        ),
        Index(
            "ix_repository_attachments_workspace_repository_state",
            "organization_id",
            "repository_id",
            "state",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(48), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    chat_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    attached_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    attached_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    detached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SqlAlchemyRepositoryCatalogStore:
    def __init__(
        self,
        database_url: str | Engine,
        *,
        host_key: str | None = None,
        configured_roots: list[str] | None = None,
    ):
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
        self._host_key = _normalize_host_key(host_key) if host_key else _default_host_key()
        self._configured_roots = configured_roots or []
        self._lock = threading.Lock()

    @property
    def host_key(self) -> str:
        return self._host_key

    def list_local_repositories(self, organization_id: str | uuid.UUID) -> dict[str, Any]:
        workspace_uuid = _to_uuid(organization_id)
        with self._lock, self._sessions() as session:
            persisted = session.scalars(
                select(PlatformRepository)
                .where(
                    PlatformRepository.organization_id == workspace_uuid,
                    PlatformRepository.host_key == self._host_key,
                )
                .order_by(PlatformRepository.display_name, PlatformRepository.canonical_root)
            ).all()
            items = [self._repository_summary(repository) for repository in persisted]

        known_fingerprints = {item["root_fingerprint"] for item in items}
        for configured_root in self._configured_roots:
            try:
                resolved = _resolve_local_working_folder(configured_root)
            except ValueError:
                continue
            fingerprint = _root_fingerprint(self._host_key, resolved)
            if fingerprint in known_fingerprints:
                continue
            items.append(
                self._path_summary(
                    organization_id=workspace_uuid,
                    repository_path=resolved,
                    registered=False,
                )
            )
            known_fingerprints.add(fingerprint)

        items.sort(key=lambda item: (str(item["name"]).casefold(), str(item["path"]).casefold()))
        for item in items:
            item.pop("root_fingerprint", None)
        return {"items": items, "next_page_id": None}

    def register_local_repository(
        self,
        organization_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
        repository_path: str,
        *,
        expected_root_object_identity: str | None = None,
    ) -> dict[str, Any]:
        resolved = _resolve_local_working_folder(repository_path)
        root_object_identity = directory_object_identity(resolved)
        if (
            expected_root_object_identity is not None
            and root_object_identity != str(expected_root_object_identity)
        ):
            raise ValueError(
                "working folder object changed after review; review the folder again"
            )
        workspace_uuid = _to_uuid(organization_id)
        user_uuid = _to_uuid(user_id)
        fingerprint = _root_fingerprint(self._host_key, resolved)
        branch = _local_branch_name(resolved)
        vcs_kind = _vcs_kind_for_path(resolved)
        validation_code = (
            "git-root-verified" if vcs_kind == "git" else "working-folder-verified"
        )
        now = _now()

        with self._lock, self._sessions() as session:
            session.execute(
                text(
                    "select pg_advisory_xact_lock("
                    "hashtextextended(:claim_key, 0))"
                ),
                {
                    "claim_key": (
                        f"pdo.repository:{workspace_uuid}:{self._host_key}:{fingerprint}"
                    )
                },
            )
            repository = session.scalar(
                select(PlatformRepository).where(
                    PlatformRepository.organization_id == workspace_uuid,
                    PlatformRepository.host_key == self._host_key,
                    PlatformRepository.root_fingerprint == fingerprint,
                )
            )
            if repository is None:
                repository = PlatformRepository(
                    public_id=_new_repository_public_id(),
                    organization_id=workspace_uuid,
                    host_key=self._host_key,
                    display_name=resolved.name or str(resolved),
                    canonical_root=str(resolved),
                    root_fingerprint=fingerprint,
                    vcs_kind=vcs_kind,
                    default_branch=branch,
                    status="ready",
                    last_verified_at=now,
                    last_validation_code=validation_code,
                    created_by_user_id=user_uuid,
                    created_at=now,
                    updated_at=now,
                )
                session.add(repository)
            else:
                repository.display_name = resolved.name or str(resolved)
                repository.canonical_root = str(resolved)
                repository.vcs_kind = vcs_kind
                repository.default_branch = branch
                repository.status = "ready"
                repository.last_verified_at = now
                repository.last_validation_code = validation_code
                repository.updated_at = now
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                repository = session.scalar(
                    select(PlatformRepository).where(
                        PlatformRepository.organization_id == workspace_uuid,
                        PlatformRepository.host_key == self._host_key,
                        PlatformRepository.root_fingerprint == fingerprint,
                    )
                )
                if repository is None:
                    raise
            summary = self._repository_summary(repository)
            summary.pop("root_fingerprint", None)
            return summary

    def inspect_local_repository_lifecycle(
        self,
        organization_id: str | uuid.UUID,
        repository_path: str,
    ) -> dict[str, Any]:
        """Resolve one host folder and its catalog ownership without mutating it."""

        resolved = _resolve_local_working_folder(repository_path)
        root_object_identity = directory_object_identity(resolved)
        workspace_uuid = _to_uuid(organization_id)
        fingerprint = _root_fingerprint(self._host_key, resolved)
        with self._sessions() as session:
            repository = session.scalar(
                select(PlatformRepository).where(
                    PlatformRepository.organization_id == workspace_uuid,
                    PlatformRepository.host_key == self._host_key,
                    PlatformRepository.root_fingerprint == fingerprint,
                )
            )
            binding = None
            claim = None
            if repository is not None:
                binding = session.scalar(
                    select(ProjectRepositoryBinding).where(
                        ProjectRepositoryBinding.organization_id == workspace_uuid,
                        ProjectRepositoryBinding.repository_id == repository.id,
                    )
                )
                claim = session.scalar(
                    select(ProjectFolderLifecycleClaim).where(
                        ProjectFolderLifecycleClaim.organization_id == workspace_uuid,
                        ProjectFolderLifecycleClaim.repository_id == repository.id,
                        ProjectFolderLifecycleClaim.state.in_(
                            _LIVE_LIFECYCLE_CLAIM_STATES
                        ),
                    )
                )
            now = _now()
            return {
                "path": str(resolved),
                "root_fingerprint": fingerprint,
                "root_object_identity": root_object_identity,
                "repository_id": repository.public_id if repository is not None else None,
                "repository_internal_id": (
                    str(repository.id) if repository is not None else None
                ),
                "repository_status": repository.status if repository is not None else None,
                "bound_project_id": (
                    str(binding.project_id) if binding is not None else None
                ),
                "claim_id": claim.public_id if claim is not None else None,
                "claim_project_id": (
                    str(claim.project_id) if claim is not None else None
                ),
                "claim_repository_id": (
                    repository.public_id
                    if claim is not None and repository is not None
                    else None
                ),
                "claim_user_id": (
                    str(claim.claimed_by_user_id) if claim is not None else None
                ),
                "claim_operation": claim.operation if claim is not None else None,
                "claim_command_endpoint": (
                    claim.command_endpoint if claim is not None else None
                ),
                "claim_root_object_identity": (
                    claim.root_object_identity if claim is not None else None
                ),
                "claim_source_identity": (
                    [
                        claim.source_pdo_organization_public_id,
                        claim.source_pdo_project_public_id,
                    ]
                    if claim is not None
                    and claim.source_pdo_organization_public_id is not None
                    and claim.source_pdo_project_public_id is not None
                    else None
                ),
                "claim_state": claim.state if claim is not None else None,
                "claim_attempt_version": (
                    int(claim.attempt_version) if claim is not None else None
                ),
                "claim_lease_active": bool(
                    claim is not None
                    and claim.state == "executing"
                    and claim.lease_expires_at is not None
                    and claim.lease_expires_at > now
                ),
            }

    def create_or_resume_project_lifecycle_claim(
        self,
        *,
        organization_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
        repository_path: str,
        expected_root_object_identity: str,
        operation: str,
        command_endpoint: str,
        source_pdo_identity: tuple[str, str] | None,
        name: str,
        description: str,
        goals: str,
    ) -> dict[str, Any]:
        """Atomically reserve folder, project, membership, and recovery claim."""

        normalized_operation = str(operation or "").strip()
        if normalized_operation not in {"create", "adopt"}:
            raise ValueError("only create or adopt can start a project lifecycle claim")
        if normalized_operation == "create" and source_pdo_identity is not None:
            raise ValueError("create lifecycle claim cannot have a source PDO identity")
        if normalized_operation == "adopt" and source_pdo_identity is None:
            raise ValueError("adopt lifecycle claim requires the reviewed source PDO identity")
        title = str(name or "").strip()
        if not title:
            raise ValueError("name is required")
        normalized_endpoint = str(command_endpoint or "").strip()
        if not normalized_endpoint:
            raise ValueError("lifecycle command endpoint is required")

        resolved = _resolve_local_working_folder(repository_path)
        root_identity = directory_object_identity(resolved)
        if root_identity != str(expected_root_object_identity or "").strip():
            raise ValueError(
                "working folder object changed after review; review the folder again"
            )
        workspace_uuid = _to_uuid(organization_id)
        user_uuid = _to_uuid(user_id)
        fingerprint = _root_fingerprint(self._host_key, resolved)
        branch = _local_branch_name(resolved)
        vcs_kind = _vcs_kind_for_path(resolved)
        now = _now()

        with self._lock, self._sessions() as session:
            session.execute(
                text(
                    "select pg_advisory_xact_lock("
                    "hashtextextended(:claim_key, 0))"
                ),
                {
                    "claim_key": (
                        f"pdo.project-folder:{workspace_uuid}:"
                        f"{self._host_key}:{fingerprint}"
                    )
                },
            )
            repository = session.scalar(
                select(PlatformRepository)
                .where(
                    PlatformRepository.organization_id == workspace_uuid,
                    PlatformRepository.host_key == self._host_key,
                    PlatformRepository.root_fingerprint == fingerprint,
                )
                .with_for_update()
            )
            if repository is None:
                repository = PlatformRepository(
                    public_id=_new_repository_public_id(),
                    organization_id=workspace_uuid,
                    host_key=self._host_key,
                    display_name=resolved.name or str(resolved),
                    canonical_root=str(resolved),
                    root_fingerprint=fingerprint,
                    vcs_kind=vcs_kind,
                    default_branch=branch,
                    status="ready",
                    last_verified_at=now,
                    last_validation_code=(
                        "git-root-verified"
                        if vcs_kind == "git"
                        else "working-folder-verified"
                    ),
                    created_by_user_id=user_uuid,
                    created_at=now,
                    updated_at=now,
                )
                session.add(repository)
                session.flush()
            else:
                if directory_object_identity(repository.canonical_root) != root_identity:
                    raise ProjectRepositoryConflictError(
                        "registered repository object changed after review"
                    )
                repository.display_name = resolved.name or str(resolved)
                repository.canonical_root = str(resolved)
                repository.vcs_kind = vcs_kind
                repository.default_branch = branch
                repository.status = "ready"
                repository.last_verified_at = now
                repository.updated_at = now

            active_binding = session.scalar(
                select(ProjectRepositoryBinding)
                .where(
                    ProjectRepositoryBinding.organization_id == workspace_uuid,
                    ProjectRepositoryBinding.repository_id == repository.id,
                )
                .with_for_update()
            )
            if active_binding is not None:
                raise ProjectRepositoryConflictError(
                    "selected folder is already bound to a project"
                )

            claim = session.scalar(
                select(ProjectFolderLifecycleClaim)
                .where(
                    ProjectFolderLifecycleClaim.organization_id == workspace_uuid,
                    ProjectFolderLifecycleClaim.repository_id == repository.id,
                    ProjectFolderLifecycleClaim.state.in_(
                        _LIVE_LIFECYCLE_CLAIM_STATES
                    ),
                )
                .with_for_update()
            )
            if claim is not None:
                expected_source = (
                    tuple(source_pdo_identity)
                    if source_pdo_identity is not None
                    else None
                )
                actual_source = (
                    (
                        str(claim.source_pdo_organization_public_id),
                        str(claim.source_pdo_project_public_id),
                    )
                    if claim.source_pdo_organization_public_id is not None
                    and claim.source_pdo_project_public_id is not None
                    else None
                )
                if (
                    claim.claimed_by_user_id != user_uuid
                    or claim.operation != normalized_operation
                    or claim.command_endpoint != normalized_endpoint
                    or claim.root_object_identity != root_identity
                    or actual_source != expected_source
                ):
                    raise ProjectRepositoryConflictError(
                        "selected folder has a different pending lifecycle claim"
                    )
                project = session.scalar(
                    select(Project).where(
                        Project.organization_id == workspace_uuid,
                        Project.id == claim.project_id,
                        Project.status == "active",
                    )
                )
                if project is None:
                    raise ProjectRepositoryConflictError(
                        "pending lifecycle claim has no active project"
                    )
            else:
                project = Project(
                    organization_id=workspace_uuid,
                    project_public_id=_new_project_public_id(),
                    created_by_user_id=user_uuid,
                    name=title,
                    description=str(description or "").strip(),
                    goals=str(goals or "").strip(),
                    status="active",
                    is_default=False,
                    sort_order=100,
                    created_at=now,
                    updated_at=now,
                )
                session.add(project)
                session.flush()
                session.add(
                    ProjectMembership(
                        organization_id=workspace_uuid,
                        project_id=project.id,
                        user_id=user_uuid,
                        role="owner",
                        status="active",
                        created_by_user_id=user_uuid,
                        created_at=now,
                        updated_at=now,
                    )
                )
                claim = ProjectFolderLifecycleClaim(
                    public_id=_new_lifecycle_claim_public_id(),
                    organization_id=workspace_uuid,
                    project_id=project.id,
                    repository_id=repository.id,
                    claimed_by_user_id=user_uuid,
                    operation=normalized_operation,
                    command_endpoint=normalized_endpoint,
                    root_object_identity=root_identity,
                    source_pdo_organization_public_id=(
                        source_pdo_identity[0]
                        if source_pdo_identity is not None
                        else None
                    ),
                    source_pdo_project_public_id=(
                        source_pdo_identity[1]
                        if source_pdo_identity is not None
                        else None
                    ),
                    state="pending",
                    attempt_version=1,
                    lease_id=None,
                    lease_expires_at=None,
                    created_at=now,
                    updated_at=now,
                )
                session.add(claim)
            session.commit()
            summary = self._repository_summary(repository)
            summary.pop("root_fingerprint", None)
            return {
                "claim_id": claim.public_id,
                "claim_attempt_version": int(claim.attempt_version),
                "claim_state": claim.state,
                "project_id": str(project.id),
                "project_public_id": project.project_public_id,
                "repository": summary,
            }

    def lease_project_lifecycle_claim(
        self,
        *,
        organization_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
        claim_public_id: str,
        project_id: str | uuid.UUID,
        repository_public_id: str,
        command_endpoint: str,
        root_object_identity: str,
    ) -> dict[str, Any]:
        workspace_uuid = _to_uuid(organization_id)
        user_uuid = _to_uuid(user_id)
        project_uuid = _to_uuid(project_id)
        now = _now()
        with self._lock, self._sessions() as session:
            claim = session.scalar(
                select(ProjectFolderLifecycleClaim)
                .where(
                    ProjectFolderLifecycleClaim.organization_id == workspace_uuid,
                    ProjectFolderLifecycleClaim.public_id == str(claim_public_id),
                )
                .with_for_update()
            )
            repository = session.scalar(
                select(PlatformRepository).where(
                    PlatformRepository.organization_id == workspace_uuid,
                    PlatformRepository.public_id == str(repository_public_id),
                )
            )
            if claim is None or repository is None:
                raise ProjectRepositoryConflictError(
                    "project folder lifecycle claim is unavailable"
                )
            if (
                claim.project_id != project_uuid
                or claim.repository_id != repository.id
                or claim.claimed_by_user_id != user_uuid
                or claim.command_endpoint != str(command_endpoint)
                or claim.root_object_identity != str(root_object_identity)
            ):
                raise ProjectRepositoryConflictError(
                    "project folder lifecycle claim authority changed"
                )
            if claim.state == "active":
                raise ProjectRepositoryConflictError(
                    "project folder lifecycle claim already completed"
                )
            if claim.state == "cancelled":
                raise ProjectRepositoryConflictError(
                    "project folder lifecycle claim was cancelled"
                )
            if (
                claim.state == "executing"
                and claim.lease_expires_at is not None
                and claim.lease_expires_at > now
            ):
                raise ProjectFolderLifecycleClaimBusyError(
                    "project folder lifecycle operation is already running"
                )
            claim.state = "executing"
            claim.attempt_version = int(claim.attempt_version) + 1
            claim.lease_id = _new_lifecycle_lease_id()
            claim.lease_expires_at = now + timedelta(seconds=_LIFECYCLE_LEASE_SECONDS)
            claim.last_error_code = None
            claim.updated_at = now
            session.commit()
            return {
                "claim_id": claim.public_id,
                "claim_attempt_version": int(claim.attempt_version),
                "lease_id": claim.lease_id,
                "operation": claim.operation,
                "source_pdo_identity": (
                    (
                        str(claim.source_pdo_organization_public_id),
                        str(claim.source_pdo_project_public_id),
                    )
                    if claim.source_pdo_organization_public_id is not None
                    and claim.source_pdo_project_public_id is not None
                    else None
                ),
            }

    def mark_project_lifecycle_claim_failed(
        self,
        *,
        organization_id: str | uuid.UUID,
        claim_public_id: str,
        lease_id: str,
        error_code: str,
    ) -> None:
        workspace_uuid = _to_uuid(organization_id)
        now = _now()
        with self._lock, self._sessions() as session:
            claim = session.scalar(
                select(ProjectFolderLifecycleClaim)
                .where(
                    ProjectFolderLifecycleClaim.organization_id == workspace_uuid,
                    ProjectFolderLifecycleClaim.public_id == str(claim_public_id),
                )
                .with_for_update()
            )
            if (
                claim is None
                or claim.state != "executing"
                or claim.lease_id != str(lease_id)
            ):
                return
            claim.state = "failed_recoverable"
            claim.attempt_version = int(claim.attempt_version) + 1
            claim.lease_id = None
            claim.lease_expires_at = None
            claim.last_error_code = str(error_code or "project_folder_operation_failed")[:120]
            claim.updated_at = now
            session.commit()

    def get_available_local_repository_path(
        self,
        organization_id: str | uuid.UUID,
        repository_public_id: str,
    ) -> str | None:
        """Resolve a registered repository ID to its verified path without mutation."""

        workspace_uuid = _to_uuid(organization_id)
        with self._lock, self._sessions() as session:
            repository = session.scalar(
                select(PlatformRepository).where(
                    PlatformRepository.organization_id == workspace_uuid,
                    PlatformRepository.host_key == self._host_key,
                    PlatformRepository.public_id == str(repository_public_id).strip(),
                )
            )
            if repository is None:
                return None
            available = self._available_repository_path(repository)
            return str(available) if available is not None else None

    def _available_repository_path(
        self,
        repository: PlatformRepository,
    ) -> Path | None:
        if repository.host_key != self._host_key or repository.status != "ready":
            return None
        try:
            resolved = _resolve_local_working_folder(repository.canonical_root)
        except ValueError:
            return None
        if _root_fingerprint(self._host_key, resolved) != repository.root_fingerprint:
            return None
        return resolved

    def list_project_repository_states(
        self,
        organization_id: str | uuid.UUID,
    ) -> dict[str, dict[str, Any]]:
        """Return durable binding state without conflating it with host availability."""
        workspace_uuid = _to_uuid(organization_id)
        states: dict[str, dict[str, Any]] = {}
        with self._lock, self._sessions() as session:
            rows = session.execute(
                select(
                    ProjectRepositoryBinding.project_id,
                    PlatformRepository,
                )
                .join(
                    PlatformRepository,
                    PlatformRepository.id == ProjectRepositoryBinding.repository_id,
                )
                .where(
                    ProjectRepositoryBinding.organization_id == workspace_uuid,
                    PlatformRepository.organization_id == workspace_uuid,
                )
            ).all()

        for project_id, repository in rows:
            if project_id is None:
                continue
            project_key = str(project_id)
            if project_key in states:
                continue
            available_path = self._available_repository_path(repository)
            states[project_key] = {
                "repository_id": repository.public_id,
                "bound_path": (
                    repository.canonical_root
                    if repository.host_key == self._host_key
                    else None
                ),
                "local_path": str(available_path) if available_path is not None else None,
                "available": available_path is not None,
            }
        return states

    def resolve_project_repository_custody(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
    ) -> dict[str, Any]:
        """Resolve one durable project binding to its revalidated local root."""

        organization_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        with self._lock, self._sessions() as session:
            row = session.execute(
                select(
                    ProjectRepositoryBinding,
                    PlatformRepository,
                    Organization,
                    Project,
                )
                .join(
                    PlatformRepository,
                    and_(
                        PlatformRepository.id
                        == ProjectRepositoryBinding.repository_id,
                        PlatformRepository.organization_id
                        == ProjectRepositoryBinding.organization_id,
                    ),
                )
                .join(
                    Organization,
                    Organization.id == ProjectRepositoryBinding.organization_id,
                )
                .join(
                    Project,
                    and_(
                        Project.id == ProjectRepositoryBinding.project_id,
                        Project.organization_id
                        == ProjectRepositoryBinding.organization_id,
                    ),
                )
                .where(
                    ProjectRepositoryBinding.organization_id == organization_uuid,
                    ProjectRepositoryBinding.project_id == project_uuid,
                    PlatformRepository.host_key == self._host_key,
                    PlatformRepository.status == "ready",
                    Organization.status == "active",
                    Project.status == "active",
                )
                .limit(1)
            ).first()
            if row is None:
                raise LookupError("project repository custody not found")
            binding, repository, organization, project = row
            resolved = self._available_repository_path(repository)
            if resolved is None:
                raise ValueError("project repository custody is unavailable")
            return {
                "project_repository_binding_id": str(binding.id),
                "organization_id": str(organization.id),
                "organization_public_id": organization.public_id,
                "project_id": str(project.id),
                "project_public_id": project.project_public_id,
                "repository_id": str(repository.id),
                "repository_public_id": repository.public_id,
                "repository_name": repository.display_name,
                "repository_root": str(resolved),
                "is_git": _local_git_directory(resolved) is not None,
                "continuity_initialized": (resolved / ".pdo").is_dir(),
            }

    def list_local_project_repository_custodies(self) -> list[dict[str, Any]]:
        """Enumerate locally available active project custodies for recovery."""

        custodies: list[dict[str, Any]] = []
        with self._lock, self._sessions() as session:
            rows = session.execute(
                select(
                    ProjectRepositoryBinding,
                    PlatformRepository,
                    Organization,
                    Project,
                )
                .join(
                    PlatformRepository,
                    and_(
                        PlatformRepository.id
                        == ProjectRepositoryBinding.repository_id,
                        PlatformRepository.organization_id
                        == ProjectRepositoryBinding.organization_id,
                    ),
                )
                .join(
                    Organization,
                    Organization.id == ProjectRepositoryBinding.organization_id,
                )
                .join(
                    Project,
                    and_(
                        Project.id == ProjectRepositoryBinding.project_id,
                        Project.organization_id
                        == ProjectRepositoryBinding.organization_id,
                    ),
                )
                .where(
                    PlatformRepository.host_key == self._host_key,
                    PlatformRepository.status == "ready",
                    Organization.status == "active",
                    Project.status == "active",
                )
                .order_by(Organization.public_id, Project.project_public_id)
            ).all()
            for binding, repository, organization, project in rows:
                resolved = self._available_repository_path(repository)
                if resolved is None:
                    continue
                custodies.append(
                    {
                        "project_repository_binding_id": str(binding.id),
                        "organization_id": str(organization.id),
                        "organization_public_id": organization.public_id,
                        "project_id": str(project.id),
                        "project_public_id": project.project_public_id,
                        "repository_id": str(repository.id),
                        "repository_public_id": repository.public_id,
                        "repository_name": repository.display_name,
                        "repository_root": str(resolved),
                        "is_git": _local_git_directory(resolved) is not None,
                        "continuity_initialized": (resolved / ".pdo").is_dir(),
                    }
                )
        return custodies

    def list_project_repository_paths(
        self,
        organization_id: str | uuid.UUID,
    ) -> dict[str, str]:
        """Return one currently valid local working folder per attached project."""
        return {
            project_id: str(state["local_path"])
            for project_id, state in self.list_project_repository_states(
                organization_id
            ).items()
            if state.get("local_path")
        }

    def _relocate_unavailable_project_repository(
        self,
        session: Any,
        *,
        project_binding: ProjectRepositoryBinding,
        candidate_repository: PlatformRepository,
        organization_public_id: str,
        project_public_id: str,
        user_id: uuid.UUID,
        now: datetime,
    ) -> tuple[PlatformRepository, Any]:
        bound_repository = session.scalar(
            select(PlatformRepository)
            .where(
                PlatformRepository.organization_id == project_binding.organization_id,
                PlatformRepository.id == project_binding.repository_id,
            )
            .with_for_update()
        )
        if bound_repository is None:
            raise ProjectRepositoryConflictError(
                "project repository binding is incomplete"
            )
        if bound_repository.host_key != self._host_key:
            raise ProjectRepositoryConflictError(
                "project repository is attached on a different runtime host"
            )
        if bound_repository.status != "ready":
            raise ProjectRepositoryConflictError(
                "project repository is not eligible for folder relocation"
            )
        if self._available_repository_path(bound_repository) is not None:
            raise ProjectRepositoryConflictError(
                "project's current repository is still available; refresh Project Home"
            )

        candidate_path = self._available_repository_path(candidate_repository)
        if candidate_path is None:
            raise ValueError("selected local repository is not available on this runtime host")
        candidate_binding = session.scalar(
            select(ProjectRepositoryBinding)
            .where(
                ProjectRepositoryBinding.organization_id
                == project_binding.organization_id,
                ProjectRepositoryBinding.repository_id == candidate_repository.id,
            )
            .with_for_update()
        )
        if candidate_binding is not None:
            raise ProjectRepositoryConflictError(
                "selected folder is already bound to another project"
            )

        candidate_identity = read_pdo_repository_identity(candidate_path)
        if candidate_identity is None:
            raise PdoRepositoryError(
                "pdo_recovery_identity_required",
                "Select the existing folder for this project. Its .pdo identity is required.",
            )
        if candidate_identity != (organization_public_id, project_public_id):
            raise PdoRepositoryError(
                "pdo_project_binding_mismatch",
                "The selected folder belongs to a different PDO project.",
            )
        pdo_state = ensure_pdo_repository(
            candidate_path,
            organization_public_id=organization_public_id,
            project_public_id=project_public_id,
            repair_derived_state=True,
        )

        replacement = {
            "display_name": candidate_repository.display_name,
            "canonical_root": candidate_repository.canonical_root,
            "root_fingerprint": candidate_repository.root_fingerprint,
            "vcs_kind": candidate_repository.vcs_kind,
            "default_branch": candidate_repository.default_branch,
        }
        session.delete(candidate_repository)
        session.flush()

        bound_repository.display_name = replacement["display_name"]
        bound_repository.canonical_root = replacement["canonical_root"]
        bound_repository.root_fingerprint = replacement["root_fingerprint"]
        bound_repository.vcs_kind = replacement["vcs_kind"]
        bound_repository.default_branch = replacement["default_branch"]
        bound_repository.status = "ready"
        bound_repository.pdo_schema_version = int(pdo_state.manifest["schema_version"])
        bound_repository.last_verified_at = now
        bound_repository.last_validation_code = "project-folder-relocated"
        bound_repository.updated_at = now
        project_binding.bound_by_user_id = user_id
        project_binding.updated_at = now
        return bound_repository, pdo_state

    def create_repository_conversation(
        self,
        *,
        identity_store: Any | None,
        organization_id: str | uuid.UUID,
        organization_public_id: str,
        user_id: str | uuid.UUID,
        repository_public_id: str,
        project_id: str | uuid.UUID | None = None,
        project_public_id: str | None = None,
        reuse_existing: bool = False,
        initialize_repository: bool = True,
        require_existing_binding: bool = False,
        recover_unavailable: bool = False,
        restore_project_membership: bool = False,
        expected_root_object_identity: str | None = None,
        lifecycle_claim_public_id: str | None = None,
        lifecycle_claim_lease_id: str | None = None,
    ) -> dict[str, Any]:
        workspace_uuid = _to_uuid(organization_id)
        user_uuid = _to_uuid(user_id)
        if (project_id is None) != (project_public_id is None):
            raise ValueError("project_id and project_public_id must be provided together")
        if (lifecycle_claim_public_id is None) != (lifecycle_claim_lease_id is None):
            raise ValueError("lifecycle claim and lease must be provided together")
        if project_id is None:
            raise ValueError("project_id and project_public_id are required")
        else:
            project_uuid = _to_uuid(project_id)
            target_project_public_id = str(project_public_id or "").strip()
            if not target_project_public_id:
                raise ValueError("project_public_id is required")
        now = _now()

        with self._lock, self._sessions() as session:
            project = session.scalar(
                select(Project).where(
                    Project.organization_id == workspace_uuid,
                    Project.id == project_uuid,
                    Project.project_public_id == target_project_public_id,
                    Project.status == "active",
                ).with_for_update()
            )
            if project is None:
                raise LookupError("project not found")
            project_membership = session.scalar(
                select(ProjectMembership).where(
                    ProjectMembership.organization_id == workspace_uuid,
                    ProjectMembership.project_id == project_uuid,
                    ProjectMembership.user_id == user_uuid,
                )
            )
            if project_membership is None or project_membership.status != "active":
                if not restore_project_membership:
                    raise LookupError("project not found")
                if project_membership is None:
                    project_membership = ProjectMembership(
                        organization_id=workspace_uuid,
                        project_id=project_uuid,
                        user_id=user_uuid,
                        role="owner",
                        status="active",
                        created_by_user_id=user_uuid,
                        disabled_at=None,
                    )
                    session.add(project_membership)
                else:
                    project_membership.status = "active"
                    project_membership.disabled_at = None
                    project_membership.role = "owner"
                    project_membership.updated_at = now
            repository = session.scalar(
                select(PlatformRepository).where(
                    PlatformRepository.organization_id == workspace_uuid,
                    PlatformRepository.host_key == self._host_key,
                    PlatformRepository.public_id == str(repository_public_id).strip(),
                ).with_for_update()
            )
            if repository is None:
                raise LookupError("local repository not found on this runtime host")
            if repository.status != "ready":
                raise ValueError(f"local repository is {repository.status}")

            lifecycle_claim = None
            if lifecycle_claim_public_id is not None:
                lifecycle_claim = session.scalar(
                    select(ProjectFolderLifecycleClaim)
                    .where(
                        ProjectFolderLifecycleClaim.organization_id == workspace_uuid,
                        ProjectFolderLifecycleClaim.public_id
                        == str(lifecycle_claim_public_id),
                    )
                    .with_for_update()
                )
                if (
                    lifecycle_claim is None
                    or lifecycle_claim.state != "executing"
                    or lifecycle_claim.lease_id != str(lifecycle_claim_lease_id)
                    or lifecycle_claim.project_id != project_uuid
                    or lifecycle_claim.repository_id != repository.id
                    or lifecycle_claim.claimed_by_user_id != user_uuid
                ):
                    raise ProjectRepositoryConflictError(
                        "project folder lifecycle claim is not owned by this execution"
                    )

            project_binding = session.scalar(
                select(ProjectRepositoryBinding)
                .where(
                    ProjectRepositoryBinding.organization_id == workspace_uuid,
                    ProjectRepositoryBinding.project_id == project_uuid,
                )
                .with_for_update()
            )
            repository_binding = session.scalar(
                select(ProjectRepositoryBinding)
                .where(
                    ProjectRepositoryBinding.organization_id == workspace_uuid,
                    ProjectRepositoryBinding.repository_id == repository.id,
                )
                .with_for_update()
            )
            if (
                repository_binding is not None
                and repository_binding.project_id != project_uuid
            ):
                raise ProjectRepositoryConflictError(
                    "selected folder is already bound to another project"
                )
            if require_existing_binding and project_binding is None:
                raise PdoRepositoryError(
                    "pdo_repository_not_attached",
                    "This project needs an attached folder before you can start a chat.",
                )
            recovered_pdo_state = None
            if project_binding is not None and project_binding.repository_id != repository.id:
                if not recover_unavailable:
                    raise ProjectRepositoryConflictError(
                        "project is already bound to a different repository"
                    )
                repository, recovered_pdo_state = (
                    self._relocate_unavailable_project_repository(
                        session,
                        project_binding=project_binding,
                        candidate_repository=repository,
                        organization_public_id=organization_public_id,
                        project_public_id=target_project_public_id,
                        user_id=user_uuid,
                        now=now,
                    )
                )
            if project_binding is None:
                session.add(
                    ProjectRepositoryBinding(
                        id=uuid.uuid4(),
                        organization_id=workspace_uuid,
                        project_id=project_uuid,
                        repository_id=repository.id,
                        bound_by_user_id=user_uuid,
                        created_at=now,
                        updated_at=now,
                    )
                )

            try:
                resolved = _resolve_local_working_folder(repository.canonical_root)
            except ValueError as exc:
                raise ValueError("local repository is not available on this runtime host") from exc
            if _root_fingerprint(self._host_key, resolved) != repository.root_fingerprint:
                raise ValueError("local repository root identity changed; verify it before opening a room")
            actual_root_object_identity = directory_object_identity(resolved)
            expected_object_identity = str(
                expected_root_object_identity
                or (
                    lifecycle_claim.root_object_identity
                    if lifecycle_claim is not None
                    else ""
                )
            ).strip()
            if (
                expected_object_identity
                and actual_root_object_identity != expected_object_identity
            ):
                raise ProjectRepositoryConflictError(
                    "local repository object changed after review"
                )

            if initialize_repository:
                # Initial attachment owns filesystem initialization. Later chats
                # may reuse the binding, but must only validate the existing
                # control plane so ordinary project members cannot trigger host
                # filesystem mutation.
                pdo_state = recovered_pdo_state or ensure_pdo_repository(
                    resolved,
                    organization_public_id=organization_public_id,
                    project_public_id=target_project_public_id,
                    repair_derived_state=True,
                )
                repository.pdo_schema_version = int(pdo_state.manifest["schema_version"])
            else:
                inspection = inspect_pdo_repository(resolved)
                if inspection.status != "ready":
                    raise PdoRepositoryError(
                        inspection.error_code or "pdo_repository_not_ready",
                        "The project PDO control plane is not ready on this runtime host.",
                    )
                if lifecycle_claim is not None:
                    repository.pdo_schema_version = REPOSITORY_SCHEMA_VERSION

            branch = _local_branch_name(resolved)
            repository.vcs_kind = _vcs_kind_for_path(resolved)
            repository.default_branch = branch
            repository.last_verified_at = now
            repository.last_validation_code = (
                "git-root-verified"
                if repository.vcs_kind == "git"
                else "working-folder-verified"
            )
            repository.updated_at = now

            if reuse_existing:
                existing_attachment = session.scalar(
                    select(RepositoryAttachment)
                    .where(
                        RepositoryAttachment.organization_id == workspace_uuid,
                        RepositoryAttachment.repository_id == repository.id,
                        RepositoryAttachment.project_id == project_uuid,
                        RepositoryAttachment.state == "active",
                    )
                    .order_by(RepositoryAttachment.attached_at.asc())
                )
                if existing_attachment is not None:
                    existing_chat = session.get(
                        ChatSession,
                        existing_attachment.chat_session_id,
                    )
                    existing_conversation = None
                    if existing_chat is not None and existing_chat.status == "active":
                        existing_conversation = session.scalar(
                            select(HomeConversation).where(
                                HomeConversation.organization_id == workspace_uuid,
                                HomeConversation.uid == existing_chat.session_hash,
                            )
                        )
                    if existing_conversation is not None:
                        existing_conversation.selected_branch = branch
                        existing_conversation.url = organization_project_session_url(
                            existing_chat.session_hash,
                            organization_public_id,
                            target_project_public_id,
                        )
                        existing_conversation.updated_at = _now_iso(now)
                        parent = session.scalar(
                            select(ProjectSession).where(
                                ProjectSession.organization_id == workspace_uuid,
                                ProjectSession.project_id == project_uuid,
                                ProjectSession.session_hash == existing_chat.session_hash,
                                ProjectSession.status == "active",
                            )
                        )
                        if parent is None:
                            parent = ProjectSession(
                                session_hash=existing_chat.session_hash,
                                organization_id=workspace_uuid,
                                project_id=project_uuid,
                                created_by_user_id=existing_chat.created_by_user_id,
                                status="active",
                                created_at=existing_chat.created_at,
                                updated_at=existing_chat.updated_at,
                            )
                            session.add(parent)
                            session.flush()
                            membership = ProjectSessionChat(
                                project_session_id=parent.id,
                                chat_session_id=existing_chat.id,
                                chat_hash=main_chat_hash(existing_chat.id),
                                position=0,
                                is_main=True,
                                is_open=True,
                                created_at=existing_chat.created_at,
                                updated_at=existing_chat.updated_at,
                            )
                            session.add(membership)
                            session.flush()
                            existing_catalog = {
                                "project_session_id": str(parent.id),
                                "session_hash": parent.session_hash,
                                "created_by_user_id": str(parent.created_by_user_id),
                                "status": "active",
                                "archived_at": None,
                                "created_at": parent.created_at.isoformat(),
                                "updated_at": parent.updated_at.isoformat(),
                                "items": (
                                    {
                                        "project_session_id": str(parent.id),
                                        "project_session_chat_id": str(membership.id),
                                        "chat_session_id": str(existing_chat.id),
                                        "chat_session_hash": existing_chat.session_hash,
                                        "created_by_user_id": str(
                                            existing_chat.created_by_user_id
                                        ),
                                        "chat_hash": membership.chat_hash,
                                        "title": existing_chat.title,
                                        "position": 0,
                                        "is_main": True,
                                        "is_open": True,
                                        "status": existing_chat.status,
                                        "archived_at": (
                                            existing_chat.archived_at.isoformat()
                                            if existing_chat.archived_at is not None
                                            else None
                                        ),
                                        "created_at": membership.created_at.isoformat(),
                                        "updated_at": membership.updated_at.isoformat(),
                                    },
                                ),
                            }
                        else:
                            chat_rows = session.execute(
                                select(ProjectSessionChat, ChatSession)
                                .join(
                                    ChatSession,
                                    ChatSession.id == ProjectSessionChat.chat_session_id,
                                )
                                .where(
                                    ProjectSessionChat.project_session_id == parent.id,
                                    ChatSession.status == "active",
                                )
                            ).all()
                            existing_items = tuple(
                                {
                                    "project_session_id": str(parent.id),
                                    "project_session_chat_id": str(membership.id),
                                    "chat_session_id": str(chat.id),
                                    "chat_session_hash": chat.session_hash,
                                    "created_by_user_id": str(chat.created_by_user_id),
                                    "chat_hash": membership.chat_hash,
                                    "title": chat.title,
                                    "position": membership.position,
                                    "is_main": membership.is_main,
                                    "is_open": membership.is_open,
                                    "status": chat.status,
                                    "archived_at": (
                                        chat.archived_at.isoformat()
                                        if chat.archived_at is not None
                                        else None
                                    ),
                                    "created_at": membership.created_at.isoformat(),
                                    "updated_at": max(
                                        membership.updated_at,
                                        chat.updated_at,
                                    ).isoformat(),
                                }
                                for membership, chat in chat_rows
                            )
                            main_item = next(
                                (item for item in existing_items if item["is_main"]),
                                None,
                            )
                            if main_item is None:
                                raise PdoRepositoryError(
                                    "pdo_chat_catalog_invalid",
                                    "The project session has no main chat.",
                                )
                            existing_catalog = {
                                "project_session_id": str(parent.id),
                                "session_hash": parent.session_hash,
                                "created_by_user_id": str(parent.created_by_user_id),
                                "status": (
                                    "archived"
                                    if parent.archived_at is not None
                                    else "active"
                                ),
                                "archived_at": (
                                    parent.archived_at.isoformat()
                                    if parent.archived_at is not None
                                    else None
                                ),
                                "created_at": parent.created_at.isoformat(),
                                "updated_at": parent.updated_at.isoformat(),
                                "items": existing_items,
                            }
                        PdoChatBundleWriter(resolved).reconcile(
                            organization_public_id=organization_public_id,
                            project_public_id=target_project_public_id,
                            catalog=existing_catalog,
                        )
                        if directory_object_identity(resolved) != actual_root_object_identity:
                            raise ProjectRepositoryConflictError(
                                "local repository object changed during room creation"
                            )
                        if lifecycle_claim is not None:
                            lifecycle_claim.state = "active"
                            lifecycle_claim.attempt_version = (
                                int(lifecycle_claim.attempt_version) + 1
                            )
                            lifecycle_claim.lease_id = None
                            lifecycle_claim.lease_expires_at = None
                            lifecycle_claim.last_error_code = None
                            lifecycle_claim.updated_at = _now()
                        try:
                            session.commit()
                        except SQLAlchemyError as exc:
                            session.rollback()
                            raise RepositoryAttachmentCommitError(
                                "repository attachment commit outcome is unknown"
                            ) from exc
                        return {
                            "id": existing_chat.session_hash,
                            "title": existing_conversation.title,
                            "project_id": target_project_public_id,
                            "selected_repository": repository.public_id,
                            "selected_branch": existing_conversation.selected_branch,
                            "git_provider": "local",
                            "status": existing_conversation.status,
                            "url": existing_conversation.url,
                            "created_at": existing_conversation.created_at,
                            "updated_at": existing_conversation.updated_at,
                        }

            session_hash = _new_session_hash()
            title = repository.display_name[:160]
            chat_session = ChatSession(
                id=uuid.uuid4(),
                session_hash=session_hash,
                organization_id=workspace_uuid,
                created_by_user_id=user_uuid,
                project_id=project_uuid,
                title=title,
                mode="repository",
                status="active",
                created_at=now,
                updated_at=now,
            )
            attachment = RepositoryAttachment(
                id=uuid.uuid4(),
                public_id=f"ratt_{uuid.uuid4().hex}",
                organization_id=workspace_uuid,
                repository_id=repository.id,
                chat_session_id=chat_session.id,
                project_id=project_uuid,
                state="active",
                attached_by_user_id=user_uuid,
                attached_at=now,
            )
            conversation = HomeConversation(
                organization_id=workspace_uuid,
                uid=session_hash,
                title=title,
                selected_repository=repository.public_id,
                selected_branch=branch,
                git_provider="local",
                status="ready",
                url=organization_project_session_url(
                    session_hash,
                    organization_public_id,
                    target_project_public_id,
                ),
                suggested_task_json="{}",
                initial_message="",
                created_at=_now_iso(now),
                updated_at=_now_iso(now),
            )
            project_session = ProjectSession(
                session_hash=session_hash,
                organization_id=workspace_uuid,
                project_id=project_uuid,
                created_by_user_id=user_uuid,
                status="active",
                created_at=now,
                updated_at=now,
            )
            session.add_all([chat_session, attachment, conversation, project_session])
            session.flush()
            initial_chat_hash = main_chat_hash(chat_session.id)
            main_membership = ProjectSessionChat(
                project_session_id=project_session.id,
                chat_session_id=chat_session.id,
                chat_hash=initial_chat_hash,
                position=0,
                is_main=True,
                is_open=True,
                created_at=now,
                updated_at=now,
            )
            session.add(main_membership)
            session.flush()
            PdoChatBundleWriter(resolved).reconcile(
                organization_public_id=organization_public_id,
                project_public_id=target_project_public_id,
                catalog={
                    "project_session_id": str(project_session.id),
                    "session_hash": session_hash,
                    "created_by_user_id": str(user_uuid),
                    "status": "active",
                    "archived_at": None,
                    "created_at": now.isoformat(),
                    "updated_at": now.isoformat(),
                    "items": (
                        {
                            "project_session_id": str(project_session.id),
                            "project_session_chat_id": str(main_membership.id),
                            "chat_session_id": str(chat_session.id),
                            "chat_session_hash": session_hash,
                            "created_by_user_id": str(user_uuid),
                            "chat_hash": initial_chat_hash,
                            "title": title,
                            "position": 0,
                            "is_main": True,
                            "is_open": True,
                            "status": "active",
                            "archived_at": None,
                            "created_at": now.isoformat(),
                            "updated_at": now.isoformat(),
                        },
                    ),
                },
            )
            if directory_object_identity(resolved) != actual_root_object_identity:
                raise ProjectRepositoryConflictError(
                    "local repository object changed during room creation"
                )
            if lifecycle_claim is not None:
                lifecycle_claim.state = "active"
                lifecycle_claim.attempt_version = int(lifecycle_claim.attempt_version) + 1
                lifecycle_claim.lease_id = None
                lifecycle_claim.lease_expires_at = None
                lifecycle_claim.last_error_code = None
                lifecycle_claim.updated_at = _now()
            try:
                session.commit()
            except SQLAlchemyError as exc:
                session.rollback()
                raise RepositoryAttachmentCommitError(
                    "repository attachment commit outcome is unknown"
                ) from exc

            return {
                "id": session_hash,
                "title": title,
                "project_id": target_project_public_id,
                "selected_repository": repository.public_id,
                "selected_branch": conversation.selected_branch,
                "git_provider": "local",
                "status": "ready",
                "url": conversation.url,
                "created_at": conversation.created_at,
                "updated_at": conversation.updated_at,
            }

    def create_bound_project_conversation(
        self,
        *,
        organization_id: str | uuid.UUID,
        organization_public_id: str,
        user_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        project_public_id: str,
        require_existing_binding: bool = False,
    ) -> dict[str, Any] | None:
        """Create a new room using the existing project binding."""

        workspace_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        with self._lock, self._sessions() as session:
            binding = session.scalar(
                select(ProjectRepositoryBinding).where(
                    ProjectRepositoryBinding.organization_id == workspace_uuid,
                    ProjectRepositoryBinding.project_id == project_uuid,
                )
            )
            if binding is None:
                return None
            repository = session.scalar(
                select(PlatformRepository).where(
                    PlatformRepository.organization_id == workspace_uuid,
                    PlatformRepository.id == binding.repository_id,
                    PlatformRepository.host_key == self._host_key,
                )
            )
            if repository is None:
                raise ValueError(
                    "The project's repository is not available on this runtime host."
                )
            repository_public_id = repository.public_id

        return self.create_repository_conversation(
            identity_store=None,
            organization_id=workspace_uuid,
            organization_public_id=organization_public_id,
            user_id=user_id,
            repository_public_id=repository_public_id,
            project_id=project_uuid,
            project_public_id=project_public_id,
            reuse_existing=False,
            initialize_repository=False,
            require_existing_binding=require_existing_binding,
        )

    def resolve_attached_repository(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        chat_session_id: str | uuid.UUID,
    ) -> dict[str, Any]:
        """Resolve and revalidate the exact active repository attachment."""
        workspace_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        chat_session_uuid = _to_uuid(chat_session_id)
        with self._lock, self._sessions() as session:
            row = session.execute(
                select(
                    PlatformRepository,
                    RepositoryAttachment,
                    ProjectRepositoryBinding,
                    Organization,
                    Project,
                )
                .join(
                    RepositoryAttachment,
                    RepositoryAttachment.repository_id == PlatformRepository.id,
                )
                .join(
                    ProjectRepositoryBinding,
                    and_(
                        ProjectRepositoryBinding.organization_id
                        == RepositoryAttachment.organization_id,
                        ProjectRepositoryBinding.project_id
                        == RepositoryAttachment.project_id,
                        ProjectRepositoryBinding.repository_id
                        == RepositoryAttachment.repository_id,
                    ),
                )
                .join(
                    Organization,
                    Organization.id == RepositoryAttachment.organization_id,
                )
                .join(
                    Project,
                    and_(
                        Project.id == RepositoryAttachment.project_id,
                        Project.organization_id
                        == RepositoryAttachment.organization_id,
                    ),
                )
                .where(
                    PlatformRepository.organization_id == workspace_uuid,
                    PlatformRepository.host_key == self._host_key,
                    PlatformRepository.status == "ready",
                    RepositoryAttachment.organization_id == workspace_uuid,
                    RepositoryAttachment.project_id == project_uuid,
                    RepositoryAttachment.chat_session_id == chat_session_uuid,
                    RepositoryAttachment.state == "active",
                    Organization.status == "active",
                    Project.status == "active",
                )
                .order_by(RepositoryAttachment.attached_at.desc())
                .limit(1)
            ).first()
            if row is None:
                raise LookupError("room repository attachment not found")
            repository, attachment, binding, organization, project = row
            if repository.status != "ready":
                raise ValueError("attached repository is unavailable")
            try:
                resolved = _resolve_local_working_folder(repository.canonical_root)
            except ValueError as exc:
                raise ValueError("attached repository is unavailable") from exc
            if _root_fingerprint(self._host_key, resolved) != repository.root_fingerprint:
                raise ValueError("attached repository root identity changed")
            return {
                "repository_id": str(repository.id),
                "repository_public_id": repository.public_id,
                "repository_name": repository.display_name,
                "repository_root": str(resolved),
                "project_repository_binding_id": str(binding.id),
                "repository_attachment_id": str(attachment.id),
                "repository_attachment_public_id": attachment.public_id,
                "organization_id": str(organization.id),
                "organization_public_id": organization.public_id,
                "project_id": str(project.id),
                "project_public_id": project.project_public_id,
                "chat_session_id": str(attachment.chat_session_id),
                "is_git": _local_git_directory(resolved) is not None,
                "continuity_initialized": (resolved / ".pdo").is_dir(),
            }

    def move_conversation_to_project(
        self,
        *,
        organization_id: str | uuid.UUID,
        organization_public_id: str,
        session_hash: str,
        user_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        project_public_id: str,
    ) -> bool:
        """Move one conversation and its repository attachment atomically."""
        workspace_uuid = _to_uuid(organization_id)
        user_uuid = _to_uuid(user_id)
        project_uuid = _to_uuid(project_id)
        normalized_session_hash = str(session_hash or "").strip()
        normalized_project_public_id = str(project_public_id or "").strip()
        if not normalized_session_hash or not normalized_project_public_id:
            raise ValueError("conversation project scope is incomplete")

        with self._lock, self._sessions() as session:
            chat_session = session.scalar(
                select(ChatSession).where(
                    ChatSession.organization_id == workspace_uuid,
                    ChatSession.session_hash == normalized_session_hash,
                    ChatSession.status == "active",
                ).with_for_update()
            )
            if chat_session is None:
                return False

            # Project-session adoption takes the same ChatSession row lock
            # before inserting membership. Ownership therefore cannot appear
            # between this check and the project update below.
            session_owner_project_id = session.scalar(
                text(
                    """
                    select ps.project_id
                      from project_session_chats psc
                      join project_sessions ps
                        on ps.id = psc.project_session_id
                     where psc.chat_session_id = :chat_session_id
                       and ps.organization_id = :organization_id
                       and ps.status = 'active'
                     limit 1
                    """
                ),
                {
                    "chat_session_id": chat_session.id,
                    "organization_id": workspace_uuid,
                },
            )
            if (
                session_owner_project_id is not None
                and session_owner_project_id != project_uuid
            ):
                raise SessionChatProjectOwnershipError(
                    "A session-owned chat cannot move independently of its parent session."
                )

            project = session.scalar(
                select(Project).where(
                    Project.id == project_uuid,
                    Project.organization_id == workspace_uuid,
                    Project.project_public_id == normalized_project_public_id,
                    Project.status == "active",
                ).with_for_update()
            )
            if project is None:
                raise ValueError("project not found in workspace")

            required_project_ids = {project_uuid}
            if chat_session.project_id is not None:
                required_project_ids.add(chat_session.project_id)
            membership_project_ids = set(
                session.scalars(
                    select(ProjectMembership.project_id).where(
                        ProjectMembership.organization_id == workspace_uuid,
                        ProjectMembership.project_id.in_(required_project_ids),
                        ProjectMembership.user_id == user_uuid,
                        ProjectMembership.status == "active",
                    )
                ).all()
            )
            if not required_project_ids.issubset(membership_project_ids):
                raise LookupError("conversation not found")

            active_runtime_id = session.scalar(
                text(
                    """
                    select id
                      from agent_runtime_sessions
                     where organization_id = :organization_id
                       and chat_session_id = :chat_session_id
                       and status in (
                           'resolving', 'launching', 'reconnecting', 'online', 'stopping', 'stop_failed'
                       )
                     limit 1
                    """
                ),
                {
                    "organization_id": workspace_uuid,
                    "chat_session_id": chat_session.id,
                },
            )
            if active_runtime_id is not None:
                raise ConversationRuntimeActiveError(
                    "conversation cannot move while an agent runtime is active"
                )

            attachment = session.scalar(
                select(RepositoryAttachment).where(
                    RepositoryAttachment.organization_id == workspace_uuid,
                    RepositoryAttachment.chat_session_id == chat_session.id,
                )
            )
            if attachment is not None and attachment.project_id != project_uuid:
                raise ProjectRepositoryConflictError(
                    "repository-backed conversations cannot move between projects; "
                    "open the destination project's own room instead"
                )

            # Terminal runtime history follows the conversation. Active rows
            # are rejected above, so no live wrapper can retain stale project
            # credentials while this durable ownership change commits.
            session.execute(
                text(
                    """
                    update agent_runtime_sessions
                       set project_id = :project_id,
                           updated_at = :updated_at
                     where organization_id = :organization_id
                       and chat_session_id = :chat_session_id
                    """
                ),
                {
                    "project_id": project_uuid,
                    "updated_at": _now(),
                    "organization_id": workspace_uuid,
                    "chat_session_id": chat_session.id,
                },
            )

            if attachment is not None:
                project_binding = session.scalar(
                    select(ProjectRepositoryBinding).where(
                        ProjectRepositoryBinding.organization_id == workspace_uuid,
                        ProjectRepositoryBinding.project_id == project_uuid,
                    )
                )
                if (
                    project_binding is not None
                    and project_binding.repository_id != attachment.repository_id
                ):
                    raise ProjectRepositoryConflictError(
                        "destination project is bound to a different repository"
                    )
                if project_binding is None:
                    raise ProjectRepositoryConflictError(
                        "attached repository is missing its project binding"
                    )
            home_conversation = session.scalar(
                select(HomeConversation).where(
                    HomeConversation.organization_id == workspace_uuid,
                    HomeConversation.uid == normalized_session_hash,
                )
            )

            chat_session.project_id = project_uuid
            if attachment is not None:
                attachment.project_id = project_uuid
            if home_conversation is not None:
                home_conversation.url = organization_project_session_url(
                    normalized_session_hash,
                    str(organization_public_id or "").strip(),
                    normalized_project_public_id,
                )
                home_conversation.updated_at = _now_iso()
            session.commit()
            return True

    def resolve_project_room(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        chat_session_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any] | None:
        """Return an active main project room with an active repository attachment."""
        organization_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        query = (
            select(ChatSession, RepositoryAttachment, ProjectSessionChat)
            .join(
                RepositoryAttachment,
                and_(
                    RepositoryAttachment.chat_session_id == ChatSession.id,
                    RepositoryAttachment.organization_id == ChatSession.organization_id,
                    RepositoryAttachment.project_id == ChatSession.project_id,
                ),
            )
            .join(
                ProjectSessionChat,
                ProjectSessionChat.chat_session_id == ChatSession.id,
            )
            .join(
                ProjectSession,
                ProjectSession.id == ProjectSessionChat.project_session_id,
            )
            .join(
                Project,
                and_(
                    Project.id == ChatSession.project_id,
                    Project.organization_id == ChatSession.organization_id,
                ),
            )
            .join(
                ProjectRepositoryBinding,
                and_(
                    ProjectRepositoryBinding.organization_id == ChatSession.organization_id,
                    ProjectRepositoryBinding.project_id == ChatSession.project_id,
                    ProjectRepositoryBinding.repository_id == RepositoryAttachment.repository_id,
                ),
            )
            .where(
                ChatSession.organization_id == organization_uuid,
                ChatSession.project_id == project_uuid,
                ChatSession.status == "active",
                ChatSession.archived_at.is_(None),
                RepositoryAttachment.state == "active",
                ProjectSessionChat.is_main.is_(True),
                ProjectSession.organization_id == organization_uuid,
                ProjectSession.project_id == project_uuid,
                ProjectSession.status == "active",
                ProjectSession.archived_at.is_(None),
                Project.status == "active",
                Project.archived_at.is_(None),
            )
            .order_by(ChatSession.created_at.asc(), ChatSession.id.asc())
        )
        if chat_session_id is not None:
            query = query.where(ChatSession.id == _to_uuid(chat_session_id))
        with self._sessions() as session:
            row = session.execute(query.limit(1)).first()
            if row is None:
                return None
            chat, attachment, membership = row
            return {
                "chat_session_id": str(chat.id),
                "session_hash": chat.session_hash,
                "title": chat.title,
                "project_session_id": str(membership.project_session_id),
                "repository_attachment_id": str(attachment.id),
                "repository_attachment_public_id": attachment.public_id,
                "repository_id": str(attachment.repository_id),
            }

    def _repository_summary(self, repository: PlatformRepository) -> dict[str, Any]:
        repository_path = Path(repository.canonical_root)
        try:
            resolved = _resolve_local_working_folder(repository.canonical_root)
            fingerprint_matches = (
                _root_fingerprint(self._host_key, resolved) == repository.root_fingerprint
            )
        except ValueError:
            resolved = repository_path
            fingerprint_matches = False
        available = fingerprint_matches
        continuity = inspect_pdo_repository(resolved) if available else None
        is_git = (
            _local_git_directory(resolved) is not None
            if available
            else repository.vcs_kind == "git"
        )
        return {
            "id": repository.public_id,
            "name": repository.display_name,
            "path": repository.canonical_root,
            "branch": _local_branch_name(resolved) if available else repository.default_branch,
            "is_git": is_git,
            "continuity_initialized": bool(
                continuity is not None and continuity.status == "ready"
            ),
            "continuity_status": continuity.status if continuity is not None else "unavailable",
            "continuity_agent_count": continuity.agent_count if continuity is not None else 0,
            "continuity_error_code": continuity.error_code if continuity is not None else None,
            "available": available,
            "registered": True,
            "status": repository.status if available else "missing",
            "root_fingerprint": repository.root_fingerprint,
        }

    def _path_summary(
        self,
        *,
        organization_id: uuid.UUID,
        repository_path: Path,
        registered: bool,
    ) -> dict[str, Any]:
        fingerprint = _root_fingerprint(self._host_key, repository_path)
        is_git = _local_git_directory(repository_path) is not None
        continuity = inspect_pdo_repository(repository_path)
        return {
            "id": _provisional_repository_public_id(organization_id, fingerprint),
            "name": repository_path.name or str(repository_path),
            "path": str(repository_path),
            "branch": _local_branch_name(repository_path),
            "is_git": is_git,
            "continuity_initialized": continuity.status == "ready",
            "continuity_status": continuity.status,
            "continuity_agent_count": continuity.agent_count,
            "continuity_error_code": continuity.error_code,
            "available": True,
            "registered": registered,
            "status": "ready",
            "root_fingerprint": fingerprint,
        }
