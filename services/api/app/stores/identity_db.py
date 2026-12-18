"""SQLAlchemy-backed identity, organization, project, and chat-session store."""

from __future__ import annotations

import base64
from contextlib import contextmanager
import re
import secrets
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import (
    and_,
    Boolean,
    BigInteger,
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
    func,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, aliased, mapped_column, sessionmaker

from app.auth import tokens as auth_tokens
from app.auth.passwords import hash_password, verify_password
from app.database import create_database_engine, normalize_database_url
from app.stores.base import Base


def _now() -> datetime:
    return datetime.now(UTC)


def _opaque_segment(length: int) -> str:
    segment = ""
    while len(segment) < length:
        segment += secrets.token_urlsafe(length).replace("-", "").replace("_", "")
    return segment[:length]


def _new_public_id() -> str:
    # Bare route id: no tenancy prefix in browser-visible URLs.
    return _opaque_segment(12)


def _new_project_public_id() -> str:
    return _opaque_segment(16).lower()


def _new_test_id_public_id() -> str:
    return f"tid_{_opaque_segment(20).lower()}"


def _new_session_hash() -> str:
    return _opaque_segment(24)


DEFAULT_PROJECT_NAME = "Default project"
DEFAULT_PROJECT_DESCRIPTION = "Default project group for normal organization sessions."


class ProjectHasAgents(RuntimeError):
    """The agent identity FK prevents removal of this project."""


class DefaultProjectCreationRetired(RuntimeError):
    """Default project creation was retired; create an explicit project."""
SINGLE_OWNER_SETUP_LOCK_KEY = 704361238123
ACCOUNT_KIND_HUMAN = "human"
ACCOUNT_KIND_TEST = "test"
VALID_ACCOUNT_KINDS = frozenset({ACCOUNT_KIND_HUMAN, ACCOUNT_KIND_TEST})
VALID_ORGANIZATION_ROLES = frozenset({"owner", "admin", "member"})
VALID_TEST_ID_STATUSES = frozenset({"active", "inactive"})
SESSION_ISSUANCE_LOCK_TIMEOUT_SECONDS = 15.0
SESSION_ISSUANCE_LOCK_RETRY_SECONDS = 0.025


class HostedOwnerActivationGrant(Base):
    __tablename__ = "hosted_owner_activation_grant"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_hosted_owner_activation_singleton"),
        CheckConstraint("length(token_digest) = 64", name="ck_hosted_owner_activation_digest"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SingleOwnerSetupConflict(ValueError):
    """The local owner cannot be configured without guessing or overwriting state."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class TestIdConflict(ValueError):
    """A Test ID lifecycle mutation would violate an ownership boundary."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class OrganizationCreationError(RuntimeError):
    """A user-scoped organization creation was refused before or during its transaction."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


RECOVERY_KEY_PROVIDER = "pdo_recovery_key"


class PersonalAccountError(ValueError):
    """An account change could not be completed using the current credentials."""


class CredentialChangedDuringLogin(RuntimeError):
    """The password credential changed after verification but before issuance."""


class SessionIssuanceBusy(RuntimeError):
    """The per-user issuance fence did not become available within its bound."""


def session_issuance_lock_name(user_id: str | uuid.UUID) -> str:
    return f"pdo.auth.session-issuance:{_to_uuid(user_id)}"


def _encode_recent_page_id(updated_at: datetime, session_hash: str) -> str:
    raw = f"{updated_at.isoformat()}|{session_hash}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_recent_page_id(page_id: str) -> tuple[datetime, str]:
    padded = page_id + "=" * (-len(page_id) % 4)
    raw = base64.urlsafe_b64decode(padded.encode()).decode()
    updated_iso, session_hash = raw.split("|", 1)
    return datetime.fromisoformat(updated_iso.replace("Z", "+00:00")), session_hash


def _normalize_email(email: str) -> str:
    return str(email or "").strip().lower()


def _to_uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint(
            "test_id_public_id",
            name="uq_users_test_id_public_id",
        ),
        CheckConstraint(
            "account_kind IN ('human', 'test')",
            name="ck_users_account_kind",
        ),
        CheckConstraint(
            "(account_kind = 'test' AND test_id_public_id IS NOT NULL) OR "
            "(account_kind = 'human' AND test_id_public_id IS NULL)",
            name="ck_users_test_id_public_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    email_normalized: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    account_kind: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=ACCOUNT_KIND_HUMAN,
        server_default=ACCOUNT_KIND_HUMAN,
    )
    test_id_public_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class AuthCredential(Base):
    __tablename__ = "auth_credentials"
    __table_args__ = (
        UniqueConstraint("provider", "email_normalized", name="uq_auth_credentials_provider_email"),
        UniqueConstraint(
            "provider", "provider_account_id", name="uq_auth_credentials_provider_account"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    # Immutable account id at the provider (OAuth); NULL for password rows.
    provider_account_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    email_normalized: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class AuthLoginAttempt(Base):
    """Password-login throttle state (Phase 0 auth plan v2, Task 4).

    One row per hashed identifier (the submitted email — existence-agnostic,
    so throttle behavior leaks nothing about accounts). Distinct from
    auth_oauth_attempts, which is OAuth state/PKCE storage.
    """

    __tablename__ = "auth_login_attempts"
    __table_args__ = (
        Index("ix_auth_login_attempts_identifier_hash", "identifier_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    identifier_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        Index("ix_auth_sessions_active_organization_id", "active_organization_id"),
        Index("ix_auth_sessions_active_project_id", "active_project_id"),
        Index("ix_auth_sessions_active_chat_session_id", "active_chat_session_id"),
        Index(
            "ix_auth_sessions_active_project_session_chat_id",
            "active_project_session_chat_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    active_organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="SET NULL"),
        nullable=True,
    )
    active_project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
    )
    active_chat_session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("chat_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    active_project_session_chat_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("project_session_chats.id", ondelete="SET NULL"),
        nullable=True,
    )
    session_token_hash: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class AuthOAuthAttempt(Base):
    """Server-side OAuth attempt: hashed single-use state + expiry.

    Borrowed shape (lean subset) from writing-system's auth_oauth_attempts —
    the state secret is stored hashed and consumed exactly once.
    """

    __tablename__ = "auth_oauth_attempts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    state_hash: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    code_verifier: Mapped[str | None] = mapped_column(Text, nullable=True)  # PKCE
    return_to: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="started")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuthOAuthCompletion(Base):
    """Single-use browser completion ticket after IdP callback."""

    __tablename__ = "auth_oauth_completions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    ticket_hash: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    tier: Mapped[str] = mapped_column(String(40), nullable=False, default="free")
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class OrganizationMembership(Base):
    __tablename__ = "organization_memberships"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "user_id",
            name="uq_organization_memberships_organization_user",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )


class OrganizationCreationReceipt(Base):
    __tablename__ = "organization_creation_receipts"
    __table_args__ = (
        UniqueConstraint(
            "actor_user_id",
            "idempotency_key_hash",
            name="uq_organization_creation_receipts_actor_key",
        ),
        CheckConstraint(
            "length(idempotency_key_hash) = 64",
            name="ck_organization_creation_receipts_key_hash",
        ),
        CheckConstraint(
            "length(name_fingerprint) = 64",
            name="ck_organization_creation_receipts_name_fingerprint",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source_organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    source_organization_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    name_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    target_organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    target_organization_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "project_public_id",
            name="uq_projects_organization_public",
        ),
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_projects_organization_id",
        ),
        Index("ix_projects_organization_created", "organization_id", "created_at"),
        Index("ix_projects_organization_name", "organization_id", "name"),
        Index("ix_projects_organization_public", "organization_id", "project_public_id"),
        Index(
            "uq_projects_organization_default",
            "organization_id",
            unique=True,
            postgresql_where=text("is_default"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    goals: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    working_location: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unassigned"
    )
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProjectMembership(Base):
    __tablename__ = "project_memberships"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_project_memberships_project",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "project_id",
            "user_id",
            name="uq_project_memberships_project_user",
        ),
        CheckConstraint(
            "role in ('owner', 'editor', 'viewer')",
            name="ck_project_memberships_role",
        ),
        CheckConstraint(
            "status in ('active', 'disabled')",
            name="ck_project_memberships_status",
        ),
        Index("ix_project_memberships_user_status", "user_id", "status", "updated_at"),
        Index(
            "ix_project_memberships_project_status",
            "organization_id",
            "project_id",
            "status",
            "updated_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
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
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    __table_args__ = (
        CheckConstraint("next_message_sequence BETWEEN 0 AND 2147483648", name="ck_chat_sessions_message_high_water"),
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_chat_sessions_id_organization_id",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            "project_id",
            name="uq_chat_sessions_full_project_scope",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_chat_sessions_organization_project",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_chat_sessions_workspace_updated_recent",
            "organization_id",
            "updated_at",
            "session_hash",
            postgresql_where=text("archived_at IS NULL"),
        ),
        Index(
            "ix_chat_sessions_workspace_archived_recent",
            "organization_id",
            "archived_at",
            "session_hash",
            postgresql_where=text("archived_at IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    session_hash: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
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
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        nullable=False,
        index=True,
    )
    next_message_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    title: Mapped[str | None] = mapped_column(String(240), nullable=True)
    mode: Mapped[str] = mapped_column(String(40), nullable=False, default="scratch")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_now,
        onupdate=_now,
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (
        UniqueConstraint(
            "chat_session_id", "sequence", name="uq_chat_messages_session_sequence"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    chat_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(),
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now)


def allocate_chat_message_sequence(db: Session, chat_session_id: uuid.UUID) -> int:
    """The one retained allocator; caller owns commit/rollback and callbacks."""
    from app.schemas.chat_submissions import SubmissionError
    row = db.scalar(select(ChatSession).where(ChatSession.id == chat_session_id)
                    .with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise SubmissionError("message.scope_not_found")
    value = row.next_message_sequence
    if value < 0 or value > 2147483647:
        raise SubmissionError("message.sequence_exhausted")
    row.next_message_sequence = value + 1
    db.flush()
    return value


class SqlAlchemyIdentityStore:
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
        # Multi-statement mutations retain a process-local guard. Read paths use
        # independent SQLAlchemy sessions so Supabase latency cannot serialize every
        # authenticated request through one global lock.
        self._lock = threading.Lock()

    def create_user(
        self,
        *,
        email: str,
        display_name: str,
        account_kind: str = ACCOUNT_KIND_HUMAN,
    ) -> dict[str, Any]:
        normalized_account_kind = str(account_kind or "").strip().lower()
        if normalized_account_kind not in VALID_ACCOUNT_KINDS:
            raise ValueError("account_kind must be 'human' or 'test'")
        user = User(
            email_normalized=_normalize_email(email),
            display_name=str(display_name or "").strip(),
            status="active",
            account_kind=normalized_account_kind,
            test_id_public_id=(
                _new_test_id_public_id()
                if normalized_account_kind == ACCOUNT_KIND_TEST
                else None
            ),
        )
        with self._lock, self._sessions() as session:
            session.add(user)
            session.commit()
            return self._user_dict(user)

    def create_test_id(
        self,
        *,
        organization_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        email: str,
        display_name: str,
        password_hash: str,
        role: str = "member",
    ) -> dict[str, Any]:
        normalized_email = _normalize_email(email)
        cleaned_name = str(display_name or "").strip()
        cleaned_role = str(role or "").strip().lower()
        if not normalized_email:
            raise ValueError("email is required")
        if not cleaned_name:
            raise ValueError("display_name is required")
        if not password_hash:
            raise ValueError("password hash is required")
        if cleaned_role not in VALID_ORGANIZATION_ROLES:
            raise ValueError("role must be owner, admin, or member")

        organization_uuid = _to_uuid(organization_id)
        creator_uuid = _to_uuid(created_by_user_id)
        with self._lock, self._sessions() as session:
            organization = session.get(Organization, organization_uuid)
            creator_membership = session.scalar(
                select(OrganizationMembership).where(
                    OrganizationMembership.organization_id == organization_uuid,
                    OrganizationMembership.user_id == creator_uuid,
                    OrganizationMembership.role == "owner",
                    OrganizationMembership.status == "active",
                )
            )
            if (
                organization is None
                or organization.status != "active"
                or creator_membership is None
            ):
                raise TestIdConflict("owner_required")
            if session.scalar(
                select(User.id).where(User.email_normalized == normalized_email)
            ) is not None:
                raise TestIdConflict("email_conflict")

            user = User(
                email_normalized=normalized_email,
                display_name=cleaned_name,
                status="active",
                account_kind=ACCOUNT_KIND_TEST,
                test_id_public_id=_new_test_id_public_id(),
            )
            session.add(user)
            session.flush()
            session.add(
                AuthCredential(
                    user_id=user.id,
                    provider="password",
                    email_normalized=normalized_email,
                    password_hash=password_hash,
                )
            )
            membership = OrganizationMembership(
                organization_id=organization_uuid,
                user_id=user.id,
                role=cleaned_role,
                status="active",
            )
            session.add(membership)
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise TestIdConflict("email_conflict") from exc
            return self._test_id_dict(user, membership)

    def list_test_ids(
        self,
        *,
        organization_id: str | uuid.UUID,
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.execute(
                select(User, OrganizationMembership)
                .join(
                    OrganizationMembership,
                    OrganizationMembership.user_id == User.id,
                )
                .where(
                    OrganizationMembership.organization_id == _to_uuid(organization_id),
                    OrganizationMembership.status == "active",
                    User.account_kind == ACCOUNT_KIND_TEST,
                )
                .order_by(User.created_at, User.id)
            ).all()
            return [self._test_id_dict(user, membership) for user, membership in rows]

    def set_test_id_status(
        self,
        *,
        organization_id: str | uuid.UUID,
        test_id_public_id: str,
        status: str,
    ) -> dict[str, Any] | None:
        cleaned_status = str(status or "").strip().lower()
        if cleaned_status not in VALID_TEST_ID_STATUSES:
            raise ValueError("status must be active or inactive")
        with self._lock, self._sessions() as session:
            row = session.execute(
                select(User, OrganizationMembership)
                .join(
                    OrganizationMembership,
                    OrganizationMembership.user_id == User.id,
                )
                .where(
                    OrganizationMembership.organization_id == _to_uuid(organization_id),
                    OrganizationMembership.status == "active",
                    User.account_kind == ACCOUNT_KIND_TEST,
                    User.test_id_public_id == str(test_id_public_id or "").strip(),
                )
                .with_for_update()
            ).first()
            if row is None:
                return None
            user, membership = row
            user.status = cleaned_status
            if cleaned_status == "inactive":
                sessions = session.scalars(
                    select(AuthSession)
                    .where(
                        AuthSession.user_id == user.id,
                        AuthSession.status == "active",
                    )
                    .with_for_update()
                ).all()
                for auth_session in sessions:
                    auth_session.status = "revoked"
            session.commit()
            return self._test_id_dict(user, membership)

    def delete_test_id(
        self,
        *,
        organization_id: str | uuid.UUID,
        test_id_public_id: str,
    ) -> bool:
        organization_uuid = _to_uuid(organization_id)
        with self._lock, self._sessions() as session:
            user = session.scalar(
                select(User)
                .join(
                    OrganizationMembership,
                    OrganizationMembership.user_id == User.id,
                )
                .where(
                    OrganizationMembership.organization_id == organization_uuid,
                    OrganizationMembership.status == "active",
                    User.account_kind == ACCOUNT_KIND_TEST,
                    User.test_id_public_id == str(test_id_public_id or "").strip(),
                )
                .with_for_update()
            )
            if user is None:
                return False
            user_uuid = user.id
            membership_count = session.scalar(
                select(func.count())
                .select_from(OrganizationMembership)
                .where(OrganizationMembership.user_id == user_uuid)
            ) or 0
            if membership_count != 1:
                raise TestIdConflict("multiple_organizations")
            session.delete(user)
            try:
                session.commit()
            except IntegrityError as exc:
                session.rollback()
                raise TestIdConflict("owned_records") from exc
            return True

    def create_organization(
        self,
        *,
        name: str,
        created_by_user_id: str | uuid.UUID,
        public_id: str | None = None,
        tier: str = "free",
    ) -> dict[str, Any]:
        workspace = Organization(
            public_id=(public_id or _new_public_id()).strip(),
            name=str(name or "").strip(),
            tier=(tier or "free").strip(),
            created_by_user_id=_to_uuid(created_by_user_id),
            status="active",
        )
        with self._lock, self._sessions() as session:
            session.add(workspace)
            session.commit()
            return self._organization_dict(workspace)

    def organization_creation_source_for_session(
        self,
        session: dict[str, Any],
        *,
        user_id: str | uuid.UUID,
    ) -> str | None:
        with self._sessions() as db:
            user = db.get(User, _to_uuid(user_id))
            if user is None or user.status != "active" or user.account_kind != ACCOUNT_KIND_HUMAN:
                return None
            source = self._active_organization_and_membership(
                db,
                user_id=user.id,
                auth_session_id=session.get("id"),
                for_update=False,
            )
            if source is None:
                return None
            organization, membership = source
            if organization.status != "active" or membership.status != "active" or membership.role != "owner":
                return None
            return organization.public_id

    def _active_organization_and_membership(
        self,
        db: Session,
        *,
        user_id: str | uuid.UUID,
        auth_session_id: str | uuid.UUID | None,
        for_update: bool,
    ) -> tuple[Organization, OrganizationMembership] | None:
        if not auth_session_id:
            return None
        user_uuid = _to_uuid(user_id)
        session_query = select(AuthSession).where(AuthSession.id == _to_uuid(auth_session_id))
        if for_update:
            session_query = session_query.with_for_update()
        auth_session = db.scalar(session_query)
        if (
            auth_session is None
            or auth_session.status != "active"
            or auth_session.user_id != user_uuid
        ):
            return None
        if auth_session.active_organization_id is not None:
            organization_query = select(Organization).where(
                Organization.id == auth_session.active_organization_id
            )
            if for_update:
                organization_query = organization_query.with_for_update()
            organization = db.scalar(organization_query)
            if organization is not None:
                membership_query = select(OrganizationMembership).where(
                    OrganizationMembership.organization_id == organization.id,
                    OrganizationMembership.user_id == user_uuid,
                    OrganizationMembership.status == "active",
                )
                if for_update:
                    membership_query = membership_query.with_for_update()
                membership = db.scalar(membership_query)
                if membership is not None:
                    # Preserve the account resolver's selected organization even when it is inactive;
                    # callers fail closed instead of authorizing a different owner organization.
                    return organization, membership
        fallback = (
            select(Organization, OrganizationMembership)
            .join(
                OrganizationMembership,
                OrganizationMembership.organization_id == Organization.id,
            )
            .where(
                OrganizationMembership.user_id == user_uuid,
                OrganizationMembership.status == "active",
                Organization.status == "active",
            )
            .order_by(OrganizationMembership.created_at)
            .limit(1)
        )
        if for_update:
            fallback = fallback.with_for_update()
        row = db.execute(fallback).first()
        return (row[0], row[1]) if row is not None else None

    def create_organization_for_owner(
        self,
        *,
        actor_user_id: str | uuid.UUID,
        auth_session_id: str | uuid.UUID,
        expected_organization_public_id: str,
        name: str,
        name_fingerprint: str,
        idempotency_key_hash: str,
    ) -> dict[str, Any]:
        with self._lock, self._sessions() as db:
            try:
                user = db.scalar(
                    select(User).where(User.id == _to_uuid(actor_user_id)).with_for_update()
                )
                if user is None or user.status != "active":
                    raise OrganizationCreationError(401, "invalid or expired session")
                if user.account_kind != ACCOUNT_KIND_HUMAN:
                    raise OrganizationCreationError(
                        403,
                        "managed Test IDs are restricted to their owning organization",
                    )
                source = self._active_organization_and_membership(
                    db,
                    user_id=user.id,
                    auth_session_id=auth_session_id,
                    for_update=True,
                )
                if source is None:
                    raise OrganizationCreationError(
                        409,
                        "expected organization does not match the signed-in active organization",
                    )
                source_organization, source_membership = source
                if source_organization.status != "active":
                    raise OrganizationCreationError(403, "active organization is required")
                if source_organization.public_id.strip() != expected_organization_public_id.strip():
                    raise OrganizationCreationError(
                        409,
                        "expected organization does not match the signed-in active organization",
                    )
                if source_membership.status != "active" or source_membership.role != "owner":
                    raise OrganizationCreationError(403, "organization owner role is required")
                receipt = db.scalar(
                    select(OrganizationCreationReceipt)
                    .where(
                        OrganizationCreationReceipt.actor_user_id == user.id,
                        OrganizationCreationReceipt.idempotency_key_hash == idempotency_key_hash,
                    )
                    .with_for_update()
                )
                if receipt is not None:
                    if (
                        receipt.source_organization_id != source_organization.id
                        or receipt.source_organization_public_id != source_organization.public_id
                        or receipt.name_fingerprint != name_fingerprint
                    ):
                        raise OrganizationCreationError(
                            409,
                            "idempotency key was already used for a different organization request",
                        )
                    if receipt.target_organization_id is None:
                        raise OrganizationCreationError(
                            409,
                            "organization creation target is no longer available",
                        )
                    target_row = db.execute(
                        select(Organization, OrganizationMembership)
                        .join(
                            OrganizationMembership,
                            OrganizationMembership.organization_id == Organization.id,
                        )
                        .where(
                            Organization.id == receipt.target_organization_id,
                            Organization.public_id == receipt.target_organization_public_id,
                            Organization.status == "active",
                            OrganizationMembership.user_id == user.id,
                            OrganizationMembership.status == "active",
                            OrganizationMembership.role == "owner",
                        )
                        .with_for_update()
                    ).first()
                    if target_row is None:
                        target = db.get(Organization, receipt.target_organization_id)
                        if (
                            target is None
                            or target.status != "active"
                            or target.public_id != receipt.target_organization_public_id
                        ):
                            raise OrganizationCreationError(
                                409,
                                "organization creation target is no longer available",
                            )
                        raise OrganizationCreationError(
                            403,
                            "organization creation authority was revoked",
                        )
                    target, target_membership = target_row
                    return {
                        **self._organization_dict(target),
                        "role": target_membership.role,
                    }

                public_id = None
                for _ in range(10):
                    candidate = _new_public_id()
                    taken = db.scalar(
                        select(Organization.id).where(Organization.public_id == candidate)
                    )
                    if taken is None:
                        public_id = candidate
                        break
                if public_id is None:
                    raise RuntimeError("failed to generate a unique organization public id")
                try:
                    with db.begin_nested():
                        workspace = Organization(
                            public_id=public_id,
                            name=name,
                            tier="free",
                            created_by_user_id=user.id,
                            status="active",
                        )
                        db.add(workspace)
                        db.flush()
                        membership = OrganizationMembership(
                            organization_id=workspace.id,
                            user_id=user.id,
                            role="owner",
                            status="active",
                        )
                        db.add(membership)
                        db.flush()
                        receipt = OrganizationCreationReceipt(
                            actor_user_id=user.id,
                            source_organization_id=source_organization.id,
                            source_organization_public_id=source_organization.public_id,
                            name_fingerprint=name_fingerprint,
                            idempotency_key_hash=idempotency_key_hash,
                            target_organization_id=workspace.id,
                            target_organization_public_id=workspace.public_id,
                            created_at=_now(),
                        )
                        db.add(receipt)
                        db.flush()
                except Exception:
                    db.rollback()
                    raise
                db.commit()
                return {**self._organization_dict(workspace), "role": membership.role}
            except OrganizationCreationError:
                db.rollback()
                raise
            except IntegrityError as exc:
                db.rollback()
                raise OrganizationCreationError(
                    409,
                    "organization creation conflicted; retry with the same idempotency key",
                ) from exc
            except Exception:
                db.rollback()
                raise

    def reissue_organization_public_id(
        self,
        *,
        organization_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._lock, self._sessions() as session:
            workspace = session.get(Organization, _to_uuid(organization_id))
            if workspace is None:
                return None
            for _attempt in range(10):
                workspace.public_id = _new_public_id()
                try:
                    session.commit()
                    return self._organization_dict(workspace)
                except IntegrityError:
                    session.rollback()
                    workspace = session.get(Organization, _to_uuid(organization_id))
                    if workspace is None:
                        return None
            raise RuntimeError("failed to generate a unique workspace public id")

    def add_membership(
        self,
        *,
        organization_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
        role: str,
    ) -> dict[str, Any]:
        membership = OrganizationMembership(
            organization_id=_to_uuid(organization_id),
            user_id=_to_uuid(user_id),
            role=str(role or "").strip(),
            status="active",
        )
        with self._lock, self._sessions() as session:
            session.add(membership)
            session.commit()
            return self._membership_dict(membership)

    def create_project(
        self,
        *,
        organization_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        name: str,
        description: str = "",
        goals: str = "",
        is_default: bool = False,
        working_location: str = "cloud",
    ) -> dict[str, Any]:
        title = str(name or "").strip()
        if not title:
            raise ValueError("name is required")
        location = str(working_location or "").strip().lower()
        if location not in ("computer", "cloud", "unassigned"):
            raise ValueError("working_location must be computer, cloud, or unassigned")
        organization_uuid = _to_uuid(organization_id)
        creator_uuid = _to_uuid(created_by_user_id)
        with self._lock, self._sessions() as session:
            for _attempt in range(5):
                project = Project(
                    organization_id=organization_uuid,
                    project_public_id=_new_project_public_id(),
                    created_by_user_id=creator_uuid,
                    name=title,
                    description=str(description or "").strip(),
                    goals=str(goals or "").strip(),
                    status="active",
                    working_location=location,
                    is_default=bool(is_default),
                    sort_order=0 if is_default else 100,
                )
                try:
                    session.add(project)
                    session.flush()
                    session.add(
                        ProjectMembership(
                            organization_id=organization_uuid,
                            project_id=project.id,
                            user_id=creator_uuid,
                            role="owner",
                            status="active",
                            created_by_user_id=creator_uuid,
                        )
                    )
                    session.commit()
                    return self._project_dict(project)
                except IntegrityError:
                    session.rollback()
            raise ValueError("project could not be created")

    def list_projects(self, *, organization_id: str | uuid.UUID) -> list[dict[str, Any]]:
        with self._sessions() as session:
            projects = session.scalars(
                select(Project)
                .where(
                    Project.organization_id == _to_uuid(organization_id),
                    Project.status == "active",
                )
                .order_by(Project.updated_at.desc(), Project.created_at.desc())
            ).all()
            return [self._project_dict(project) for project in projects]

    def list_projects_for_user(
        self,
        *,
        organization_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
    ) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.execute(
                select(Project, ProjectMembership)
                .join(
                    ProjectMembership,
                    ProjectMembership.project_id == Project.id,
                )
                .where(
                    Project.organization_id == _to_uuid(organization_id),
                    Project.status == "active",
                    ProjectMembership.organization_id == Project.organization_id,
                    ProjectMembership.user_id == _to_uuid(user_id),
                    ProjectMembership.status == "active",
                )
                .order_by(Project.sort_order.asc(), Project.updated_at.desc())
            ).all()
            return [
                {
                    **self._project_dict(project),
                    "membership_role": membership.role,
                }
                for project, membership in rows
            ]

    def count_chat_sessions_by_project(
        self,
        *,
        organization_id: str | uuid.UUID,
    ) -> dict[str, int]:
        workspace_uuid = _to_uuid(organization_id)
        with self._sessions() as session:
            rows = session.execute(
                select(ChatSession.project_id, func.count(ChatSession.id))
                .where(
                    ChatSession.organization_id == workspace_uuid,
                    ChatSession.project_id.is_not(None),
                    ChatSession.status == "active",
                    ChatSession.archived_at.is_(None),
                )
                .group_by(ChatSession.project_id)
            ).all()
            return {str(project_id): int(count) for project_id, count in rows if project_id}

    def update_project(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        name: str,
    ) -> dict[str, Any] | None:
        title = str(name or "").strip()
        if not title:
            raise ValueError("name is required")
        with self._lock, self._sessions() as session:
            project = session.scalar(
                select(Project).where(
                    Project.organization_id == _to_uuid(organization_id),
                    Project.id == _to_uuid(project_id),
                    Project.status == "active",
                )
            )
            if project is None:
                return None
            project.name = title
            project.updated_at = _now()
            session.commit()
            return self._project_dict(project)

    def delete_project(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
    ) -> bool:
        with self._lock, self._sessions() as session:
            project = session.scalar(
                select(Project).where(
                    Project.organization_id == _to_uuid(organization_id),
                    Project.id == _to_uuid(project_id),
                    Project.status == "active",
                ).with_for_update()
            )
            if project is None:
                return False
            from app.stores.agent_definitions_db import AgentDefinition

            if session.scalar(select(AgentDefinition.id).filter_by(
                organization_id=project.organization_id, project_id=project.id,
            ).limit(1)):
                raise ProjectHasAgents
            session.delete(project)
            try:
                session.commit()
            except IntegrityError as exc:
                constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
                if constraint == "fk_agent_definitions_organization_project":
                    raise ProjectHasAgents from exc
                raise
            return True

    def get_project(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            project = session.scalar(
                select(Project).where(
                    Project.organization_id == _to_uuid(organization_id),
                    Project.id == _to_uuid(project_id),
                    Project.status == "active",
                )
            )
            return self._project_dict(project) if project is not None else None

    def get_project_by_public_id(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_public_id: str,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            project = session.scalar(
                select(Project).where(
                    Project.organization_id == _to_uuid(organization_id),
                    Project.project_public_id
                    == str(project_public_id or "").strip().lower(),
                    Project.status == "active",
                )
            )
            return self._project_dict(project) if project is not None else None

    def get_project_membership(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            membership = session.scalar(
                select(ProjectMembership).where(
                    ProjectMembership.organization_id == _to_uuid(organization_id),
                    ProjectMembership.project_id == _to_uuid(project_id),
                    ProjectMembership.user_id == _to_uuid(user_id),
                )
            )
            return (
                self._project_membership_dict(membership)
                if membership is not None
                else None
            )

    def ensure_project_membership(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
        role: str = "owner",
    ) -> dict[str, Any]:
        workspace_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        user_uuid = _to_uuid(user_id)
        requested_role = str(role or "owner").strip() or "owner"
        with self._lock, self._sessions() as session:
            membership = session.scalar(
                select(ProjectMembership).where(
                    ProjectMembership.organization_id == workspace_uuid,
                    ProjectMembership.project_id == project_uuid,
                    ProjectMembership.user_id == user_uuid,
                )
            )
            if membership is None:
                membership = ProjectMembership(
                    organization_id=workspace_uuid,
                    project_id=project_uuid,
                    user_id=user_uuid,
                    role=requested_role,
                    status="active",
                    created_by_user_id=user_uuid,
                    disabled_at=None,
                )
                session.add(membership)
            else:
                membership.status = "active"
                membership.disabled_at = None
                if requested_role == "owner":
                    membership.role = "owner"
                membership.updated_at = _now()
            session.commit()
            return self._project_membership_dict(membership)

    def ensure_default_project(
        self,
        *,
        organization_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
    ) -> dict[str, Any]:
        raise DefaultProjectCreationRetired(
            "default project creation is retired; create an explicit project"
        )

    def create_chat_session(
        self,
        *,
        organization_id: str | uuid.UUID,
        created_by_user_id: str | uuid.UUID,
        title: str | None,
        mode: str,
        project_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any]:
        workspace_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id) if project_id is not None else None
        if project_uuid is None:
            raise ValueError("project_id is required")
        if self.get_project(
            organization_id=workspace_uuid,
            project_id=project_uuid,
        ) is None:
            raise ValueError("project not found in workspace")
        chat_session = ChatSession(
            session_hash=_new_session_hash(),
            organization_id=workspace_uuid,
            created_by_user_id=_to_uuid(created_by_user_id),
            project_id=project_uuid,
            title=title,
            mode=(mode or "scratch").strip(),
            status="active",
        )
        with self._lock, self._sessions() as session:
            session.add(chat_session)
            session.commit()
            return self._chat_session_dict(chat_session)

    def set_chat_session_project(
        self,
        *,
        organization_id: str | uuid.UUID,
        session_hash: str,
        project_id: str | uuid.UUID | None,
        updated_by_user_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        workspace_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id) if project_id is not None else None
        if project_uuid is None:
            raise ValueError("project_id is required")
        if self.get_project(organization_id=workspace_uuid, project_id=project_uuid) is None:
            raise ValueError("project not found in workspace")
        with self._lock, self._sessions() as session:
            chat_session = session.scalar(
                select(ChatSession).where(
                    ChatSession.organization_id == workspace_uuid,
                    ChatSession.session_hash == str(session_hash or "").strip(),
                    ChatSession.status == "active",
                )
            )
            if chat_session is None:
                return None
            chat_session.project_id = project_uuid
            session.commit()
            return self._chat_session_dict(chat_session)

    def append_message(
        self,
        *,
        chat_session_id: str | uuid.UUID,
        role: str,
        content: str,
        author_user_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any]:
        cs_id = _to_uuid(chat_session_id)
        with self._lock, self._sessions() as session:
            next_sequence = allocate_chat_message_sequence(session, cs_id)
            message = ChatMessage(
                chat_session_id=cs_id,
                sequence=next_sequence,
                role=str(role or "").strip(),
                content=str(content or ""),
                author_user_id=_to_uuid(author_user_id) if author_user_id is not None else None,
            )
            session.add(message)
            session.commit()
            return self._message_dict(message)

    def list_messages(self, chat_session_id: str | uuid.UUID) -> list[dict[str, Any]]:
        with self._sessions() as session:
            messages = session.scalars(
                select(ChatMessage)
                .where(ChatMessage.chat_session_id == _to_uuid(chat_session_id))
                .order_by(ChatMessage.sequence)
            ).all()
            return [self._message_dict(message) for message in messages]

    def add_password_credential(
        self,
        *,
        user_id: str | uuid.UUID,
        email_normalized: str,
        password_hash: str,
    ) -> dict[str, Any]:
        credential = AuthCredential(
            user_id=_to_uuid(user_id),
            provider="password",
            email_normalized=_normalize_email(email_normalized),
            password_hash=password_hash,
        )
        with self._lock, self._sessions() as session:
            session.add(credential)
            session.commit()
            return self._credential_dict(credential)

    def personal_account_security(
        self, user_id, *, single_owner: bool, reserved_emails: set[str]
    ) -> dict[str, bool]:
        uid = _to_uuid(user_id)
        with self._sessions() as db:
            user = db.get(User, uid)
            human = (
                user is not None
                and user.status == "active"
                and user.account_kind == ACCOUNT_KIND_HUMAN
            )
            values = {}
            if human:
                credentials = db.scalars(
                    select(AuthCredential).where(AuthCredential.user_id == uid)
                )
                values = {
                    credential.provider: credential.password_hash for credential in credentials
                }
            can_rename = bool(
                human
                and single_owner
                and user.email_normalized not in reserved_emails
                and self._active_owner_ids(db) == [uid]
            )
        password = values.get("password")
        saved = values.get(RECOVERY_KEY_PROVIDER) or ""
        return {
            "profile_edit_enabled": human,
            "password_enabled": bool(password),
            "recovery_key_enabled": bool(
                password and saved.startswith(auth_tokens.hash_token(password) + ":")
            ),
            "email_change_enabled": bool(
                password and can_rename and values.keys() <= {"password", RECOVERY_KEY_PROVIDER}
            ),
        }

    @contextmanager
    def _personal_account_transaction(self, user_id, *, current_session_id=None):
        uid = _to_uuid(user_id)
        with self._sessions.begin() as db:
            # Password login uses this same transaction fence before issuing a session.
            acquired = db.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:name, 0))"),
                {"name": session_issuance_lock_name(uid)},
            )
            if not acquired:
                raise PersonalAccountError("busy")
            user = db.scalar(
                select(User).where(User.id == uid, User.status == "active").with_for_update()
            )
            if user is None:
                raise PersonalAccountError("inactive")
            if user.account_kind != ACCOUNT_KIND_HUMAN:
                raise PersonalAccountError("managed_account")
            if current_session_id is not None:
                current = db.scalar(
                    select(AuthSession)
                    .where(
                        AuthSession.id == _to_uuid(current_session_id),
                        AuthSession.user_id == uid,
                        AuthSession.status == "active",
                    )
                    .with_for_update()
                )
                if current is None or (
                    current.expires_at is not None and current.expires_at <= _now()
                ):
                    raise PersonalAccountError("inactive")
            yield db, user

    @staticmethod
    def _personal_credential(db, user, provider):
        return db.scalar(
            select(AuthCredential)
            .where(
                AuthCredential.user_id == user.id,
                AuthCredential.email_normalized == user.email_normalized,
                AuthCredential.provider == provider,
            )
            .with_for_update()
        )

    def _confirmed_password_credential(self, db, user, password):
        credential = self._personal_credential(db, user, "password")
        if (
            not credential
            or not credential.password_hash
            or not password
            or not verify_password(credential.password_hash, password)
        ):
            raise PersonalAccountError("wrong_password")
        return credential

    @staticmethod
    def _revoke_personal_sessions(db, user_id, keep_session_id=None):
        statement = update(AuthSession).where(
            AuthSession.user_id == user_id, AuthSession.status == "active"
        )
        if keep_session_id is not None:
            statement = statement.where(AuthSession.id != _to_uuid(keep_session_id))
        db.execute(statement.values(status="revoked"))

    def edit_personal_profile(
        self, session, *, display_name, email, current_password, single_owner, reserved_emails
    ):
        try:
            with self._personal_account_transaction(
                session["user_id"], current_session_id=session["id"]
            ) as (db, user):
                if email is not None and email != user.email_normalized:
                    external = db.scalar(
                        select(AuthCredential.id)
                        .where(
                            AuthCredential.user_id == user.id,
                            AuthCredential.provider.not_in(("password", RECOVERY_KEY_PROVIDER)),
                        )
                        .limit(1)
                    )
                    if (
                        not single_owner
                        or external is not None
                        or user.email_normalized in reserved_emails
                        or self._active_owner_ids(db, lock=True) != [user.id]
                    ):
                        raise PersonalAccountError("email_managed")
                    if email in reserved_emails:
                        raise PersonalAccountError("email_unavailable")
                    credential = self._confirmed_password_credential(db, user, current_password)
                    recovery = self._personal_credential(db, user, RECOVERY_KEY_PROVIDER)
                    # Renew the credential revision so an in-flight login using the old
                    # address cannot pass the existing password-hash fence after commit.
                    previous_binding = auth_tokens.hash_token(credential.password_hash) + ":"
                    credential.password_hash = hash_password(current_password)
                    user.email_normalized = credential.email_normalized = email
                    if recovery is not None:
                        recovery.email_normalized = email
                        binding = recovery.password_hash or ""
                        if binding.startswith(previous_binding):
                            recovery.password_hash = (
                                auth_tokens.hash_token(credential.password_hash)
                                + ":"
                                + binding[len(previous_binding) :]
                            )
                    self._revoke_personal_sessions(db, user.id, session["id"])
                if display_name is not None:
                    user.display_name = display_name
                db.flush()
                return self._user_dict(user)
        except IntegrityError as error:
            if (
                getattr(error.orig, "pgcode", None) or getattr(error.orig, "sqlstate", None)
            ) != "23505":
                raise
            raise PersonalAccountError("email_unavailable") from None

    def change_personal_password(self, session, *, current_password: str, new_password: str):
        with self._personal_account_transaction(
            session["user_id"], current_session_id=session["id"]
        ) as (db, user):
            credential = self._confirmed_password_credential(db, user, current_password)
            if current_password == new_password:
                raise PersonalAccountError("unchanged_password")
            credential.password_hash = hash_password(new_password)
            recovery = self._personal_credential(db, user, RECOVERY_KEY_PROVIDER)
            if recovery is not None:
                db.delete(recovery)
            self._revoke_personal_sessions(db, user.id, session["id"])

    def replace_personal_recovery_key(self, session, *, current_password: str) -> str:
        with self._personal_account_transaction(
            session["user_id"], current_session_id=session["id"]
        ) as (db, user):
            credential = self._confirmed_password_credential(db, user, current_password)
            raw = secrets.token_hex(16).upper()
            key = "PDO-" + "-".join(raw[i : i + 4] for i in range(0, len(raw), 4))
            recovery = self._personal_credential(db, user, RECOVERY_KEY_PROVIDER)
            if recovery is None:
                recovery = AuthCredential(
                    user_id=user.id,
                    email_normalized=user.email_normalized,
                    provider=RECOVERY_KEY_PROVIDER,
                    provider_account_id=str(user.id),
                )
                db.add(recovery)
            # Bind the key to this password revision so an operator reset also invalidates it.
            recovery.password_hash = (
                auth_tokens.hash_token(credential.password_hash) + ":" + auth_tokens.hash_token(key)
            )
            return key

    def reset_personal_password(self, *, email: str, recovery_key: str, new_password: str) -> bool:
        # Locate the account, then recheck its email and key inside the issuance fence.
        with self._sessions() as db:
            uid = db.scalar(
                select(User.id).where(
                    User.email_normalized == email,
                    User.status == "active",
                    User.account_kind == ACCOUNT_KIND_HUMAN,
                )
            )
        if uid is None:
            return False
        submitted = auth_tokens.hash_token(recovery_key.strip().upper())
        with self._personal_account_transaction(uid) as (db, user):
            if user.email_normalized != email:
                return False
            recovery = self._personal_credential(db, user, RECOVERY_KEY_PROVIDER)
            password = self._personal_credential(db, user, "password")
            if recovery is None or password is None or not password.password_hash:
                return False
            expected = auth_tokens.hash_token(password.password_hash) + ":" + submitted
            if not secrets.compare_digest(recovery.password_hash or "", expected):
                return False
            if verify_password(password.password_hash, new_password):
                raise PersonalAccountError("unchanged_password")
            password.password_hash = hash_password(new_password)
            db.delete(recovery)
            self._revoke_personal_sessions(db, uid)
            return True

    def _active_owner_ids(self, session, *, lock: bool = False) -> list[uuid.UUID]:
        statement = (
            select(OrganizationMembership.user_id)
            .join(User, User.id == OrganizationMembership.user_id)
            .join(Organization, Organization.id == OrganizationMembership.organization_id)
            .where(
                OrganizationMembership.role == "owner",
                OrganizationMembership.status == "active",
                User.status == "active",
                User.account_kind == ACCOUNT_KIND_HUMAN,
                Organization.status == "active",
            )
        )
        if lock:
            statement = statement.with_for_update()
        return sorted(set(session.scalars(statement).all()), key=str)

    def single_owner_setup_state(self) -> dict[str, Any]:
        """Classify owner setup without returning credential material."""
        with self._sessions() as session:
            owner_ids = self._active_owner_ids(session)
            if not owner_ids:
                return {"status": "required", "setup_required": True}
            credential_id = session.scalar(
                select(AuthCredential.id).where(
                    AuthCredential.user_id.in_(owner_ids),
                    AuthCredential.provider == "password",
                )
            )
            if credential_id is None:
                return {"status": "required", "setup_required": True}
            return {"status": "complete", "setup_required": False}

    @staticmethod
    def _lock_single_owner_setup(session: Session) -> None:
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            session.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"),
                            {"lock_key": SINGLE_OWNER_SETUP_LOCK_KEY})

    def _require_first_hosted_owner(self, session: Session, owner_ids: list[uuid.UUID]) -> None:
        if len(owner_ids) > 1:
            raise SingleOwnerSetupConflict("ambiguous")
        if owner_ids and session.scalar(select(AuthCredential.id).where(
            AuthCredential.user_id == owner_ids[0], AuthCredential.provider == "password",
        )) is not None:
            raise SingleOwnerSetupConflict("already_configured")

    def issue_hosted_owner_activation(self, token_digest: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", token_digest):
            raise ValueError("Expected a SHA-256 digest.")
        with self._lock, self._sessions.begin() as session:
            self._lock_single_owner_setup(session)
            self._require_first_hosted_owner(session, self._active_owner_ids(session, lock=True))
            grant = session.get(HostedOwnerActivationGrant, 1, with_for_update=True)
            expires = session.scalar(select(func.clock_timestamp())) + timedelta(minutes=15)
            if grant is None:
                session.add(HostedOwnerActivationGrant(id=1, token_digest=token_digest, expires_at=expires))
            else:
                grant.token_digest = token_digest
                grant.expires_at = expires

    @staticmethod
    def _valid_hosted_grant(session: Session, token_digest: str, *, lock: bool = False):
        statement = select(HostedOwnerActivationGrant).where(
            HostedOwnerActivationGrant.id == 1,
            HostedOwnerActivationGrant.expires_at > func.clock_timestamp(),
        )
        grant = session.scalar(statement.with_for_update() if lock else statement)
        if grant is None or not secrets.compare_digest(grant.token_digest, token_digest):
            return None
        return grant

    def hosted_owner_grant_is_valid(self, token_digest: str) -> bool:
        # Reject arbitrary requests before the expensive password hash. The writer rechecks with the lock.
        with self._sessions() as session:
            return self._valid_hosted_grant(session, token_digest) is not None

    def configure_single_owner_credentials(
        self,
        *,
        email: str,
        display_name: str,
        password_hash: str,
        hosted_grant_digest: str | None = None,
    ) -> dict[str, Any]:
        """Create or configure the submitted human owner in one locked transaction."""
        normalized_email = _normalize_email(email)
        cleaned_name = str(display_name or "").strip()
        if not normalized_email:
            raise ValueError("email is required")
        if not password_hash:
            raise ValueError("password hash is required")

        with self._lock, self._sessions() as session:
            self._lock_single_owner_setup(session)
            owner_ids = self._active_owner_ids(session, lock=True)
            if hosted_grant_digest is not None:
                grant = self._valid_hosted_grant(session, hosted_grant_digest, lock=True)
                if grant is None:
                    raise SingleOwnerSetupConflict("activation_unavailable")
                self._require_first_hosted_owner(session, owner_ids)
                session.delete(grant)
            if owner_ids:
                owners = session.scalars(
                    select(User)
                    .where(User.id.in_(owner_ids))
                    .order_by(User.created_at, User.id)
                    .with_for_update()
                ).all()
                owner = next(
                    (
                        candidate
                        for candidate in owners
                        if candidate.email_normalized == normalized_email
                    ),
                    None,
                )
                if owner is None:
                    raise SingleOwnerSetupConflict("email_conflict")
                organization_row = session.execute(
                    select(Organization, OrganizationMembership)
                    .join(
                        OrganizationMembership,
                        OrganizationMembership.organization_id == Organization.id,
                    )
                    .where(
                        OrganizationMembership.user_id == owner.id,
                        OrganizationMembership.role == "owner",
                        OrganizationMembership.status == "active",
                        Organization.status == "active",
                    )
                    .order_by(OrganizationMembership.created_at)
                    .with_for_update()
                ).first()
                if organization_row is None:
                    raise SingleOwnerSetupConflict("ambiguous")
                organization = organization_row[0]
                owner_credential = session.scalar(
                    select(AuthCredential)
                    .where(
                        AuthCredential.user_id == owner.id,
                        AuthCredential.provider == "password",
                    )
                    .with_for_update()
                )
                if owner_credential is not None:
                    raise SingleOwnerSetupConflict("already_configured")
            else:
                owner = None
                organization = None

            user_conditions = [User.email_normalized == normalized_email]
            credential_conditions = [
                AuthCredential.provider == "password",
                AuthCredential.email_normalized == normalized_email,
            ]
            if owner is not None:
                user_conditions.append(User.id != owner.id)
                credential_conditions.append(AuthCredential.user_id != owner.id)

            conflicting_user = session.scalar(
                select(User).where(*user_conditions).with_for_update()
            )
            if conflicting_user is not None:
                raise SingleOwnerSetupConflict("email_conflict")

            conflicting_credential = session.scalar(
                select(AuthCredential).where(*credential_conditions).with_for_update()
            )
            if conflicting_credential is not None:
                raise SingleOwnerSetupConflict("email_conflict")

            if owner is None:
                owner = User(
                    email_normalized=normalized_email,
                    display_name=cleaned_name or normalized_email.split("@", 1)[0],
                    status="active",
                    account_kind=ACCOUNT_KIND_HUMAN,
                )
                session.add(owner)
                session.flush()
                organization = Organization(
                    public_id=_new_public_id(),
                    name=f"{owner.display_name}'s organization",
                    tier="free",
                    created_by_user_id=owner.id,
                    status="active",
                )
                session.add(organization)
                session.flush()
                session.add(
                    OrganizationMembership(
                        organization_id=organization.id,
                        user_id=owner.id,
                        role="owner",
                        status="active",
                    )
                )
            else:
                owner.email_normalized = normalized_email
                if cleaned_name:
                    owner.display_name = cleaned_name

            credential = AuthCredential(
                user_id=owner.id,
                provider="password",
                email_normalized=normalized_email,
                password_hash=password_hash,
            )
            session.add(credential)
            session.commit()
            return {
                "user": self._user_dict(owner),
                "organization": self._organization_dict(organization),
            }

    # --- auth sessions (Plan 1.5): the DB row is the single source of truth ---

    DEFAULT_SESSION_TTL_SECONDS = 60 * 60 * 24 * 14  # 14 days
    DEFAULT_IDLE_TIMEOUT_SECONDS = 60 * 60 * 8  # 8 hours
    ACTIVITY_TOUCH_INTERVAL_SECONDS = 60

    def issue_session(
        self,
        *,
        user_id: str | uuid.UUID,
        active_organization_id: str | uuid.UUID | None = None,
        active_project_id: str | uuid.UUID | None = None,
        active_chat_session_id: str | uuid.UUID | None = None,
        ttl_seconds: int | None = None,
        expected_password_credential_id: str | uuid.UUID | None = None,
        expected_password_hash: str | None = None,
    ) -> dict[str, Any]:
        if (expected_password_credential_id is None) != (expected_password_hash is None):
            raise ValueError(
                "expected password credential id and hash must be supplied together"
            )

        lock_name = session_issuance_lock_name(user_id)
        deadline = time.monotonic() + SESSION_ISSUANCE_LOCK_TIMEOUT_SECONDS
        while True:
            with self._engine.connect() as connection, connection.begin():
                acquired = bool(
                    connection.execute(
                        text(
                            "SELECT pg_try_advisory_xact_lock("
                            "hashtextextended(:lock_name, 0)"
                            ")"
                        ),
                        {"lock_name": lock_name},
                    ).scalar_one()
                )
                if acquired:
                    return self._issue_session_on_connection(
                        connection,
                        user_id=user_id,
                        active_organization_id=active_organization_id,
                        active_project_id=active_project_id,
                        active_chat_session_id=active_chat_session_id,
                        ttl_seconds=ttl_seconds,
                        expected_password_credential_id=(
                            expected_password_credential_id
                        ),
                        expected_password_hash=expected_password_hash,
                    )
            if time.monotonic() >= deadline:
                raise SessionIssuanceBusy("session issuance fence timed out")
            time.sleep(SESSION_ISSUANCE_LOCK_RETRY_SECONDS)

    def _issue_session_on_connection(
        self,
        connection,
        *,
        user_id: str | uuid.UUID,
        active_organization_id: str | uuid.UUID | None,
        active_project_id: str | uuid.UUID | None,
        active_chat_session_id: str | uuid.UUID | None,
        ttl_seconds: int | None,
        expected_password_credential_id: str | uuid.UUID | None,
        expected_password_hash: str | None,
    ) -> dict[str, Any]:
        raw_token = auth_tokens.new_session_token()
        now = _now()
        record = AuthSession(
            user_id=_to_uuid(user_id),
            active_organization_id=_to_uuid(active_organization_id)
            if active_organization_id is not None
            else None,
            active_project_id=_to_uuid(active_project_id)
            if active_project_id is not None
            else None,
            active_chat_session_id=_to_uuid(active_chat_session_id)
            if active_chat_session_id is not None
            else None,
            session_token_hash=auth_tokens.hash_token(raw_token),
            status="active",
            expires_at=now + timedelta(seconds=ttl_seconds or self.DEFAULT_SESSION_TTL_SECONDS),
            last_activity_at=now,
        )
        with Session(
            bind=connection,
            autoflush=False,
            expire_on_commit=False,
            join_transaction_mode="rollback_only",
        ) as session:
            if expected_password_credential_id is not None:
                credential = session.scalar(
                    select(AuthCredential)
                    .where(
                        AuthCredential.id
                        == _to_uuid(expected_password_credential_id),
                        AuthCredential.user_id == _to_uuid(user_id),
                        AuthCredential.provider == "password",
                    )
                    .with_for_update()
                )
                if (
                    credential is None
                    or credential.password_hash is None
                    or expected_password_hash is None
                    or not secrets.compare_digest(
                        credential.password_hash,
                        expected_password_hash,
                    )
                ):
                    raise CredentialChangedDuringLogin(
                        "password credential changed before session issuance"
                    )
            session.add(record)
            session.flush()
            result = self._session_dict(record)
            session.commit()
        result["token"] = raw_token
        return result

    def _issue_session_unfenced(
        self,
        *,
        user_id: str | uuid.UUID,
        active_organization_id: str | uuid.UUID | None = None,
        active_project_id: str | uuid.UUID | None = None,
        active_chat_session_id: str | uuid.UUID | None = None,
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        raw_token = auth_tokens.new_session_token()
        now = _now()
        record = AuthSession(
            user_id=_to_uuid(user_id),
            active_organization_id=_to_uuid(active_organization_id)
            if active_organization_id is not None
            else None,
            active_project_id=_to_uuid(active_project_id)
            if active_project_id is not None
            else None,
            active_chat_session_id=_to_uuid(active_chat_session_id)
            if active_chat_session_id is not None
            else None,
            session_token_hash=auth_tokens.hash_token(raw_token),
            status="active",
            expires_at=now + timedelta(seconds=ttl_seconds or self.DEFAULT_SESSION_TTL_SECONDS),
            last_activity_at=now,
        )
        with self._lock, self._sessions() as session:
            session.add(record)
            session.commit()
            result = self._session_dict(record)
        # The raw token leaves the store exactly once; only its SHA-256 persists.
        result["token"] = raw_token
        return result

    def validate_session(self, raw_token: str) -> dict[str, Any] | None:
        raw_token = str(raw_token or "")
        if not raw_token.startswith(auth_tokens.SESSION_TOKEN_PREFIX):
            return None
        token_hash = auth_tokens.hash_token(raw_token)
        with self._sessions() as session:
            record = session.scalar(
                select(AuthSession).where(AuthSession.session_token_hash == token_hash)
            )
            if record is None or record.status != "active":
                return None
            # This successful active-row read is the validation point for a
            # fresh session. A revoke committed afterward governs subsequent
            # validation attempts; it does not cancel a request already in flight.
            expires_at = record.expires_at
            now = _now()
            if expires_at is not None:
                if expires_at.tzinfo is None:  # some drivers return naive datetimes
                    expires_at = expires_at.replace(tzinfo=UTC)
                if expires_at <= now:
                    return None
            last_activity_at = record.last_activity_at or record.created_at
            if last_activity_at.tzinfo is None:
                last_activity_at = last_activity_at.replace(tzinfo=UTC)
            idle_deadline = last_activity_at + timedelta(seconds=self.DEFAULT_IDLE_TIMEOUT_SECONDS)
            if idle_deadline <= now:
                return None
            touch_after = last_activity_at + timedelta(seconds=self.ACTIVITY_TOUCH_INTERVAL_SECONDS)
            if touch_after <= now:
                touched_session_id = session.scalar(
                    update(AuthSession)
                    .where(
                        AuthSession.id == record.id,
                        AuthSession.status == "active",
                        AuthSession.last_activity_at == record.last_activity_at,
                    )
                    .values(last_activity_at=now)
                    .returning(AuthSession.id)
                    .execution_options(synchronize_session=False)
                )
                if touched_session_id is not None:
                    # This conditional update is the validation linearization point:
                    # a concurrent revoke either precedes it and prevents the touch,
                    # or follows it and applies to subsequent requests.
                    session.commit()
                    record.last_activity_at = now
                else:
                    session.rollback()
                    record = session.get(AuthSession, record.id, populate_existing=True)
                    if record is None or record.status != "active":
                        return None
            return self._session_dict(record)

    def revoke_session(self, raw_token: str) -> bool:
        raw_token = str(raw_token or "")
        if not raw_token.startswith(auth_tokens.SESSION_TOKEN_PREFIX):
            return False
        token_hash = auth_tokens.hash_token(raw_token)
        with self._lock, self._sessions() as session:
            record = session.scalar(
                select(AuthSession).where(AuthSession.session_token_hash == token_hash)
            )
            if record is None:
                return False
            record.status = "revoked"
            session.commit()
            return True

    # --- oauth (Plan 1.5 T5): single-use hashed state + provider credentials ---

    DEFAULT_OAUTH_ATTEMPT_TTL_SECONDS = 600

    DEFAULT_OAUTH_COMPLETION_TTL_SECONDS = 120

    def create_oauth_attempt(
        self,
        *,
        provider: str,
        code_verifier: str | None = None,
        return_to: str | None = None,
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        raw_state = auth_tokens.OAUTH_STATE_PREFIX + auth_tokens.new_session_token().removeprefix(
            auth_tokens.SESSION_TOKEN_PREFIX
        )
        record = AuthOAuthAttempt(
            provider=str(provider or "").strip(),
            state_hash=auth_tokens.hash_token(raw_state),
            code_verifier=code_verifier,
            return_to=return_to,
            status="started",
            expires_at=_now()
            + timedelta(seconds=ttl_seconds or self.DEFAULT_OAUTH_ATTEMPT_TTL_SECONDS),
        )
        with self._lock, self._sessions() as session:
            session.add(record)
            session.commit()
        # The raw state leaves the store exactly once (into the authorize URL).
        return {"id": str(record.id), "provider": record.provider, "state": raw_state}

    def consume_oauth_attempt(self, state: str) -> dict[str, Any] | None:
        """Single use: returns the attempt and marks it consumed, or None for
        unknown, expired, or already-consumed states (replay fails closed)."""
        state = str(state or "")
        if not state.startswith(auth_tokens.OAUTH_STATE_PREFIX):
            return None
        state_hash = auth_tokens.hash_token(state)
        with self._lock, self._sessions() as session:
            record = session.scalar(
                select(AuthOAuthAttempt).where(AuthOAuthAttempt.state_hash == state_hash)
            )
            if record is None or record.consumed_at is not None:
                return None
            expires_at = record.expires_at
            if expires_at.tzinfo is None:  # some drivers return naive datetimes
                expires_at = expires_at.replace(tzinfo=UTC)
            if expires_at <= _now():
                return None
            record.consumed_at = _now()
            record.status = "callback_received"
            session.commit()
            return {
                "id": str(record.id),
                "provider": record.provider,
                "code_verifier": record.code_verifier,
                "return_to": record.return_to,
            }

    def create_oauth_completion(
        self,
        *,
        payload: dict[str, Any],
        ttl_seconds: int | None = None,
    ) -> str:
        import json

        raw_ticket = (
            auth_tokens.OAUTH_COMPLETION_PREFIX
            + auth_tokens.new_session_token().removeprefix(
                auth_tokens.SESSION_TOKEN_PREFIX
            )
        )
        record = AuthOAuthCompletion(
            ticket_hash=auth_tokens.hash_token(raw_ticket),
            payload_json=json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
            expires_at=_now()
            + timedelta(seconds=ttl_seconds or self.DEFAULT_OAUTH_COMPLETION_TTL_SECONDS),
        )
        with self._lock, self._sessions() as session:
            session.add(record)
            session.commit()
        return raw_ticket

    def consume_oauth_completion(self, ticket: str) -> dict[str, Any] | None:
        import json

        ticket = str(ticket or "")
        if not ticket.startswith(auth_tokens.OAUTH_COMPLETION_PREFIX):
            return None
        ticket_hash = auth_tokens.hash_token(ticket)
        with self._lock, self._sessions() as session:
            record = session.scalar(
                select(AuthOAuthCompletion).where(AuthOAuthCompletion.ticket_hash == ticket_hash)
            )
            if record is None or record.consumed_at is not None:
                return None
            expires_at = record.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if expires_at <= _now():
                return None
            record.consumed_at = _now()
            session.commit()
            try:
                payload = json.loads(record.payload_json)
            except json.JSONDecodeError:
                return None
            return payload if isinstance(payload, dict) else None

    # --- login throttling (Phase 0 auth plan v2, Task 4) ---

    LOGIN_ATTEMPT_WINDOW_SECONDS = 15 * 60
    LOGIN_ATTEMPT_THRESHOLD = 10
    LOGIN_LOCKOUT_SECONDS = 15 * 60

    def login_locked_until(self, identifier_hash: str) -> datetime | None:
        with self._sessions() as session:
            row = session.scalar(
                select(AuthLoginAttempt).where(AuthLoginAttempt.identifier_hash == identifier_hash)
            )
            if row is None or row.locked_until is None:
                return None
            locked_until = row.locked_until
            if locked_until.tzinfo is None:
                locked_until = locked_until.replace(tzinfo=UTC)
            return locked_until if locked_until > _now() else None

    def register_login_failure(self, identifier_hash: str) -> datetime | None:
        """Record a failed login; returns locked_until when the threshold trips."""
        now = _now()
        with self._lock, self._sessions() as session:
            row = session.scalar(
                select(AuthLoginAttempt).where(AuthLoginAttempt.identifier_hash == identifier_hash)
            )
            if row is None:
                row = AuthLoginAttempt(
                    identifier_hash=identifier_hash, window_start=now, failure_count=0
                )
                session.add(row)
            window_start = row.window_start
            if window_start.tzinfo is None:
                window_start = window_start.replace(tzinfo=UTC)
            if (now - window_start).total_seconds() > self.LOGIN_ATTEMPT_WINDOW_SECONDS:
                row.window_start = now
                row.failure_count = 0
            row.failure_count += 1
            row.updated_at = now
            if row.failure_count >= self.LOGIN_ATTEMPT_THRESHOLD:
                row.locked_until = now + timedelta(seconds=self.LOGIN_LOCKOUT_SECONDS)
            session.commit()
            return row.locked_until

    def clear_login_failures(self, identifier_hash: str) -> None:
        with self._lock, self._sessions() as session:
            row = session.scalar(
                select(AuthLoginAttempt).where(AuthLoginAttempt.identifier_hash == identifier_hash)
            )
            if row is not None:
                session.delete(row)
                session.commit()

    def find_credential_by_provider_account(
        self, *, provider: str, provider_account_id: str
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            credential = session.scalar(
                select(AuthCredential).where(
                    AuthCredential.provider == str(provider or "").strip(),
                    AuthCredential.provider_account_id == str(provider_account_id or "").strip(),
                )
            )
            return self._credential_dict(credential) if credential is not None else None

    def add_oauth_credential(
        self,
        *,
        user_id: str | uuid.UUID,
        provider: str,
        provider_account_id: str,
        email_normalized: str,
    ) -> dict[str, Any]:
        credential = AuthCredential(
            user_id=_to_uuid(user_id),
            provider=str(provider or "").strip(),
            provider_account_id=str(provider_account_id or "").strip(),
            email_normalized=_normalize_email(email_normalized),
            password_hash=None,
        )
        with self._lock, self._sessions() as session:
            session.add(credential)
            session.commit()
            return self._credential_dict(credential)

    def find_password_credential(self, email: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            credential = session.scalar(
                select(AuthCredential).where(
                    AuthCredential.provider == "password",
                    AuthCredential.email_normalized == _normalize_email(email),
                )
            )
            return self._credential_dict(credential) if credential is not None else None

    # --- lookups for the tenancy seam (Plan 1.5) ---

    def get_user(self, user_id: str | uuid.UUID) -> dict[str, Any] | None:
        with self._sessions() as session:
            user = session.get(User, _to_uuid(user_id))
            return self._user_dict(user) if user is not None else None

    def find_user_by_email(self, email: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            user = session.scalar(
                select(User).where(User.email_normalized == _normalize_email(email))
            )
            return self._user_dict(user) if user is not None else None

    def get_organization_by_id(self, organization_id: str | uuid.UUID) -> dict[str, Any] | None:
        with self._sessions() as session:
            workspace = session.get(Organization, _to_uuid(organization_id))
            return self._organization_dict(workspace) if workspace is not None else None

    def list_organizations_for_user(self, user_id: str | uuid.UUID) -> list[dict[str, Any]]:
        with self._sessions() as session:
            rows = session.execute(
                select(Organization, OrganizationMembership)
                .join(
                    OrganizationMembership,
                    OrganizationMembership.organization_id == Organization.id,
                )
                .where(
                    OrganizationMembership.user_id == _to_uuid(user_id),
                    OrganizationMembership.status == "active",
                    Organization.status == "active",
                )
                .order_by(OrganizationMembership.created_at)
            ).all()
            return [
                {
                    **self._organization_dict(workspace),
                    "role": membership.role,
                }
                for workspace, membership in rows
            ]

    def get_primary_chat_session(
        self,
        organization_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        organization_uuid = _to_uuid(organization_id)
        user_uuid = _to_uuid(user_id)
        with self._sessions() as session:
            chat_session = session.scalar(
                select(ChatSession)
                .join(
                    Project,
                    (Project.id == ChatSession.project_id)
                    & (Project.organization_id == ChatSession.organization_id),
                )
                .join(
                    ProjectMembership,
                    (ProjectMembership.project_id == Project.id)
                    & (ProjectMembership.organization_id == Project.organization_id),
                )
                .where(
                    ChatSession.organization_id == organization_uuid,
                    ChatSession.created_by_user_id == user_uuid,
                    ChatSession.status == "active",
                    Project.status == "active",
                    ProjectMembership.user_id == user_uuid,
                    ProjectMembership.status == "active",
                )
                .order_by(ChatSession.created_at)
                .limit(1)
            )
            return (
                self._chat_session_dict(chat_session) if chat_session is not None else None
            )

    def list_recent_chat_sessions(
        self,
        *,
        organization_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
        project_id: str | uuid.UUID | None = None,
        limit: int = 10,
        archived: bool = False,
        page_id: str | None = None,
    ) -> dict[str, Any]:
        bounded = max(1, min(int(limit), 50))
        cursor_updated: datetime | None = None
        cursor_hash: str | None = None
        if page_id:
            try:
                cursor_updated, cursor_hash = _decode_recent_page_id(page_id)
            except (ValueError, UnicodeDecodeError):
                return {"items": [], "next_page_id": None}

        with self._sessions() as session:
            archived_filter = (
                ChatSession.archived_at.is_not(None)
                if archived
                else ChatSession.archived_at.is_(None)
            )
            stmt = (
                select(ChatSession)
                .join(
                    ProjectMembership,
                    (ProjectMembership.organization_id == ChatSession.organization_id)
                    & (ProjectMembership.project_id == ChatSession.project_id)
                    & (ProjectMembership.user_id == _to_uuid(user_id))
                    & (ProjectMembership.status == "active"),
                )
                .where(
                    ChatSession.organization_id == _to_uuid(organization_id),
                    archived_filter,
                    text(
                        "not exists ("
                        "select 1 from project_session_chats recent_child "
                        "where recent_child.chat_session_id = chat_sessions.id "
                        "and not recent_child.is_main"
                        ")"
                    ),
                )
            )
            if project_id is not None:
                stmt = stmt.where(ChatSession.project_id == _to_uuid(project_id))
            if cursor_updated is not None and cursor_hash is not None:
                order_columns = (
                    (ChatSession.archived_at, ChatSession.session_hash)
                    if archived
                    else (ChatSession.updated_at, ChatSession.session_hash)
                )
                stmt = stmt.where(
                    tuple_(*order_columns)
                    < tuple_(cursor_updated, cursor_hash)
                )
            if archived:
                stmt = stmt.order_by(
                    ChatSession.archived_at.desc(),
                    ChatSession.session_hash.desc(),
                )
            else:
                stmt = stmt.order_by(
                    ChatSession.updated_at.desc(),
                    ChatSession.session_hash.desc(),
                )
            rows = session.scalars(stmt.limit(bounded + 1)).all()

        page_rows = rows[:bounded]
        items = [self._chat_session_dict(row) for row in page_rows]
        next_page_id = None
        if len(rows) > bounded and page_rows:
            last = page_rows[-1]
            marker = last.archived_at if archived else last.updated_at
            if marker is not None:
                next_page_id = _encode_recent_page_id(marker, last.session_hash)
        return {"items": items, "next_page_id": next_page_id}

    def touch_chat_session_activity(self, chat_session_id: str | uuid.UUID) -> None:
        cs_id = _to_uuid(chat_session_id)
        with self._lock, self._sessions() as session:
            chat_session = session.get(ChatSession, cs_id)
            if chat_session is None:
                return
            chat_session.updated_at = _now()
            session.commit()

    def get_chat_session_by_hash(
        self,
        *,
        organization_id: str | uuid.UUID,
        session_hash: str,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            chat_session = session.scalar(
                select(ChatSession).where(
                    ChatSession.organization_id == _to_uuid(organization_id),
                    ChatSession.session_hash == str(session_hash or "").strip(),
                )
            )
            return (
                self._chat_session_dict(chat_session) if chat_session is not None else None
            )

    def get_chat_session_by_id(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        chat_session_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            chat_session = session.scalar(
                select(ChatSession).where(
                    ChatSession.id == _to_uuid(chat_session_id),
                    ChatSession.organization_id == _to_uuid(organization_id),
                    ChatSession.project_id == _to_uuid(project_id),
                    ChatSession.status == "active",
                )
            )
            return (
                self._chat_session_dict(chat_session) if chat_session is not None else None
            )

    def update_chat_session_metadata_for_member(
        self,
        *,
        organization_id: str | uuid.UUID,
        project_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
        session_hash: str,
        title: str | None = None,
        archived: bool | None = None,
    ) -> dict[str, Any] | None:
        cleaned_title = str(title or "").strip()[:240] if title is not None else None
        if title is not None and not cleaned_title:
            return None
        organization_uuid = _to_uuid(organization_id)
        project_uuid = _to_uuid(project_id)
        user_uuid = _to_uuid(user_id)
        with self._lock, self._sessions() as session:
            chat_session = session.scalar(
                select(ChatSession).where(
                    ChatSession.organization_id == organization_uuid,
                    ChatSession.project_id == project_uuid,
                    ChatSession.session_hash == str(session_hash or "").strip(),
                ).with_for_update()
            )
            if chat_session is None:
                return None
            from app.stores.session_chats_db import ProjectSessionChat

            session_owned = session.scalar(
                select(ProjectSessionChat.id).where(
                    ProjectSessionChat.chat_session_id == chat_session.id
                )
            )
            if session_owned is not None:
                # Session-owned chat metadata must go through the parent-locked
                # store so open-tab and archive invariants cannot be bypassed.
                return None
            membership = session.scalar(
                select(ProjectMembership).where(
                    ProjectMembership.organization_id == organization_uuid,
                    ProjectMembership.project_id == project_uuid,
                    ProjectMembership.user_id == user_uuid,
                    ProjectMembership.status == "active",
                ).with_for_update()
            )
            if membership is None:
                return None
            if archived is True:
                from app.stores.session_chats_db import assert_no_active_runtime
                assert_no_active_runtime(session, organization_id=organization_uuid,
                    project_id=project_uuid, chat_session_id=chat_session.id)
            if archived is not None:
                chat_session.archived_at = _now() if archived else None
            if cleaned_title is not None:
                chat_session.title = cleaned_title
            chat_session.updated_at = _now()
            session.commit()
            return self._chat_session_dict(chat_session)

    def active_organization_for_session(
        self,
        session: dict[str, Any],
        *,
        user_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        active_organization_id = session.get("active_organization_id")
        if active_organization_id:
            workspace = self.get_organization_by_id(active_organization_id)
            if workspace is not None:
                membership = self.get_membership(
                    organization_id=workspace["id"],
                    user_id=user_id,
                )
                if membership is not None and membership["status"] == "active":
                    return workspace
        workspaces = self.list_organizations_for_user(user_id)
        return workspaces[0] if workspaces else None

    def active_project_chat_for_session(
        self,
        session_record: dict[str, Any],
        *,
        organization_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        project_id = session_record.get("active_project_id")
        chat_session_id = session_record.get("active_chat_session_id")
        if not project_id or not chat_session_id:
            return None
        organization_uuid = _to_uuid(organization_id)
        user_uuid = _to_uuid(user_id)
        with self._sessions() as db_session:
            row = db_session.execute(
                select(ChatSession, Project)
                .join(
                    Project,
                    (Project.id == ChatSession.project_id)
                    & (Project.organization_id == ChatSession.organization_id),
                )
                .join(
                    ProjectMembership,
                    (ProjectMembership.project_id == Project.id)
                    & (ProjectMembership.organization_id == Project.organization_id),
                )
                .where(
                    ChatSession.id == _to_uuid(chat_session_id),
                    ChatSession.organization_id == organization_uuid,
                    ChatSession.project_id == _to_uuid(project_id),
                    ChatSession.status == "active",
                    Project.id == _to_uuid(project_id),
                    Project.organization_id == organization_uuid,
                    Project.status == "active",
                    ProjectMembership.user_id == user_uuid,
                    ProjectMembership.status == "active",
                )
            ).one_or_none()
            if row is None:
                return None
            chat_session, project = row
            return self._chat_session_dict(chat_session), self._project_dict(project)

    def active_project_session_chat_for_session(
        self,
        session_record: dict[str, Any],
        *,
        organization_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        membership_id = session_record.get("active_project_session_chat_id")
        # Auth stores the parent session's main message-room ChatSession id here
        # (URL session_hash owner) — not ProjectSession.id.
        parent_main_chat_session_id = session_record.get("active_chat_session_id")
        if not membership_id or not parent_main_chat_session_id:
            return None

        from app.stores.session_chats_db import ProjectSession, ProjectSessionChat

        organization_uuid = _to_uuid(organization_id)
        user_uuid = _to_uuid(user_id)
        parent_main_room = aliased(ChatSession, name="parent_main_chat_session")
        with self._sessions() as db_session:
            row = db_session.execute(
                select(ProjectSessionChat, ProjectSession, ChatSession, Project)
                .join(
                    ProjectSession,
                    ProjectSession.id == ProjectSessionChat.project_session_id,
                )
                .join(
                    ChatSession,
                    ChatSession.id == ProjectSessionChat.chat_session_id,
                )
                .join(
                    parent_main_room,
                    and_(
                        parent_main_room.session_hash == ProjectSession.session_hash,
                        parent_main_room.organization_id == ProjectSession.organization_id,
                        parent_main_room.project_id == ProjectSession.project_id,
                        parent_main_room.id == _to_uuid(parent_main_chat_session_id),
                        parent_main_room.status == "active",
                    ),
                )
                .join(
                    Project,
                    (Project.id == ProjectSession.project_id)
                    & (Project.organization_id == ProjectSession.organization_id),
                )
                .join(
                    ProjectMembership,
                    (ProjectMembership.project_id == Project.id)
                    & (ProjectMembership.organization_id == Project.organization_id),
                )
                .where(
                    ProjectSessionChat.id == _to_uuid(membership_id),
                    ProjectSessionChat.is_open.is_(True),
                    ProjectSession.organization_id == organization_uuid,
                    ProjectSession.status == "active",
                    ChatSession.status == "active",
                    Project.status == "active",
                    ProjectMembership.user_id == user_uuid,
                    ProjectMembership.status == "active",
                )
            ).one_or_none()
            if row is None:
                return None
            membership, parent, child_chat, project = row
            return {
                "session_hash": parent.session_hash,
                "chat_hash": membership.chat_hash,
                "title": child_chat.title,
                "mode": child_chat.mode,
                "project_id": str(project.id),
                "project_public_id": project.project_public_id,
                "is_main": membership.is_main,
            }

    def set_active_context_for_token(
        self,
        raw_token: str,
        *,
        organization_public_id: str,
        project_public_id: str,
        session_hash: str,
        chat_hash: str | None = None,
    ) -> dict[str, Any] | None:
        session_dict = self.validate_session(raw_token)
        if session_dict is None:
            return None
        organization_public_id = str(organization_public_id or "").strip()
        project_public_id = str(project_public_id or "").strip().lower()
        session_hash = str(session_hash or "").strip()
        chat_hash = str(chat_hash or "").strip()
        with self._sessions() as db_session:
            authority_query = (
                select(AuthSession, Organization, Project, ChatSession)
                .select_from(AuthSession)
                .join(
                    Organization,
                    and_(
                        Organization.public_id == organization_public_id,
                        Organization.status == "active",
                    ),
                )
                .join(
                    OrganizationMembership,
                    and_(
                        OrganizationMembership.organization_id == Organization.id,
                        OrganizationMembership.user_id == AuthSession.user_id,
                        OrganizationMembership.status == "active",
                    ),
                )
                .join(
                    Project,
                    and_(
                        Project.organization_id == Organization.id,
                        Project.project_public_id == project_public_id,
                        Project.status == "active",
                    ),
                )
                .join(
                    ProjectMembership,
                    and_(
                        ProjectMembership.organization_id == Organization.id,
                        ProjectMembership.project_id == Project.id,
                        ProjectMembership.user_id == AuthSession.user_id,
                        ProjectMembership.status == "active",
                    ),
                )
                .join(
                    ChatSession,
                    and_(
                        ChatSession.organization_id == Organization.id,
                        ChatSession.project_id == Project.id,
                        ChatSession.session_hash == session_hash,
                        ChatSession.status == "active",
                    ),
                )
                .where(
                    AuthSession.id == _to_uuid(session_dict["id"]),
                    AuthSession.status == "active",
                )
            )
            project_session_chat = None
            if chat_hash:
                from app.stores.session_chats_db import (
                    ProjectSession,
                    ProjectSessionChat,
                )

                child_chat = aliased(ChatSession, name="active_child_chat")
                row = db_session.execute(
                    authority_query
                    .add_columns(ProjectSessionChat, child_chat)
                    .join(
                        ProjectSession,
                        and_(
                            ProjectSession.organization_id == Organization.id,
                            ProjectSession.project_id == Project.id,
                            ProjectSession.session_hash == session_hash,
                            ProjectSession.status == "active",
                        ),
                    )
                    .join(
                        ProjectSessionChat,
                        and_(
                            ProjectSessionChat.project_session_id == ProjectSession.id,
                            ProjectSessionChat.chat_hash == chat_hash,
                            ProjectSessionChat.is_open.is_(True),
                        ),
                    )
                    .join(
                        child_chat,
                        and_(
                            child_chat.id == ProjectSessionChat.chat_session_id,
                            child_chat.status == "active",
                        ),
                    )
                    .with_for_update(of=AuthSession)
                ).one_or_none()
                if row is None:
                    return None
                record, organization, project, chat_session, membership, child = row
                project_session_chat = (membership, child)
            else:
                row = db_session.execute(
                    authority_query.with_for_update(of=AuthSession)
                ).one_or_none()
                if row is None:
                    return None
                record, organization, project, chat_session = row
            record.active_organization_id = organization.id
            record.active_project_id = project.id
            record.active_chat_session_id = chat_session.id
            record.active_project_session_chat_id = (
                project_session_chat[0].id if project_session_chat is not None else None
            )
            record.updated_at = _now()
            db_session.commit()
            result = {
                "organization": self._organization_dict(organization),
                "project": self._project_dict(project),
                "chat_session": self._chat_session_dict(chat_session),
            }
            if project_session_chat is not None:
                membership, child_chat = project_session_chat
                result["project_session_chat"] = {
                    "chat_hash": membership.chat_hash,
                    "title": child_chat.title,
                    "mode": child_chat.mode,
                    "is_main": membership.is_main,
                    "is_open": membership.is_open,
                }
            return result

    def set_active_organization_for_token(
        self,
        raw_token: str,
        *,
        organization_public_id: str,
    ) -> dict[str, Any] | None:
        session_dict = self.validate_session(raw_token)
        if session_dict is None:
            return None
        workspace = self.get_organization_by_public_id(organization_public_id)
        if workspace is None:
            return None
        membership = self.get_membership(
            organization_id=workspace["id"],
            user_id=session_dict["user_id"],
        )
        if membership is None or membership["status"] != "active":
            return None
        with self._lock, self._sessions() as session:
            record = session.get(AuthSession, _to_uuid(session_dict["id"]))
            if record is None:
                return None
            record.active_organization_id = _to_uuid(workspace["id"])
            record.active_project_id = None
            record.active_chat_session_id = None
            record.active_project_session_chat_id = None
            session.commit()
        return workspace

    def get_organization_by_public_id(self, public_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            workspace = session.scalar(
                select(Organization).where(Organization.public_id == str(public_id or "").strip())
            )
            return self._organization_dict(workspace) if workspace is not None else None

    def get_membership(
        self,
        *,
        organization_id: str | uuid.UUID,
        user_id: str | uuid.UUID,
    ) -> dict[str, Any] | None:
        with self._sessions() as session:
            membership = session.scalar(
                select(OrganizationMembership).where(
                    OrganizationMembership.organization_id == _to_uuid(organization_id),
                    OrganizationMembership.user_id == _to_uuid(user_id),
                )
            )
            return self._membership_dict(membership) if membership is not None else None

    def _session_dict(self, record: AuthSession) -> dict[str, Any]:
        return {
            "id": str(record.id),
            "user_id": str(record.user_id),
            "active_organization_id": str(record.active_organization_id)
            if record.active_organization_id is not None
            else None,
            "active_project_id": str(record.active_project_id)
            if record.active_project_id is not None
            else None,
            "active_chat_session_id": str(record.active_chat_session_id)
            if record.active_chat_session_id is not None
            else None,
            "active_project_session_chat_id": str(record.active_project_session_chat_id)
            if record.active_project_session_chat_id is not None
            else None,
            "status": record.status,
            "expires_at": record.expires_at.isoformat() if record.expires_at else None,
            "created_at": record.created_at.isoformat(),
        }

    def _user_dict(self, user: User) -> dict[str, Any]:
        return {
            "id": str(user.id),
            "email_normalized": user.email_normalized,
            "display_name": user.display_name,
            "status": user.status,
            "account_kind": user.account_kind,
            "test_id_public_id": user.test_id_public_id,
            "created_at": user.created_at.isoformat(),
            "updated_at": user.updated_at.isoformat(),
        }

    def _organization_dict(self, workspace: Organization) -> dict[str, Any]:
        return {
            "id": str(workspace.id),
            "public_id": workspace.public_id,
            "name": workspace.name,
            "tier": workspace.tier,
            "created_by_user_id": str(workspace.created_by_user_id),
            "status": workspace.status,
        }

    def _test_id_dict(
        self,
        user: User,
        membership: OrganizationMembership,
    ) -> dict[str, Any]:
        created_at = user.created_at.astimezone(UTC).isoformat()
        return {
            "id": user.test_id_public_id,
            "email": user.email_normalized,
            "display_name": user.display_name,
            "role": membership.role,
            "status": user.status,
            "created_at": created_at,
        }

    def _membership_dict(self, membership: OrganizationMembership) -> dict[str, Any]:
        return {
            "id": str(membership.id),
            "organization_id": str(membership.organization_id),
            "user_id": str(membership.user_id),
            "role": membership.role,
            "status": membership.status,
        }

    def _project_dict(self, project: Project) -> dict[str, Any]:
        return {
            "id": str(project.id),
            "project_public_id": project.project_public_id,
            "public_id": project.project_public_id,
            "organization_id": str(project.organization_id),
            "created_by_user_id": str(project.created_by_user_id),
            "name": project.name,
            "description": project.description,
            "goals": project.goals,
            "status": project.status,
            "working_location": project.working_location,
            "is_default": project.is_default,
            "sort_order": project.sort_order,
            "created_at": project.created_at.isoformat(),
            "updated_at": project.updated_at.isoformat(),
            "archived_at": project.archived_at.isoformat()
            if project.archived_at is not None
            else None,
        }

    def _project_membership_dict(
        self,
        membership: ProjectMembership,
    ) -> dict[str, Any]:
        return {
            "id": str(membership.id),
            "organization_id": str(membership.organization_id),
            "project_id": str(membership.project_id),
            "user_id": str(membership.user_id),
            "role": membership.role,
            "status": membership.status,
            "created_by_user_id": str(membership.created_by_user_id),
        }

    def _chat_session_dict(self, chat_session: ChatSession) -> dict[str, Any]:
        return {
            "id": str(chat_session.id),
            "session_hash": chat_session.session_hash,
            "organization_id": str(chat_session.organization_id),
            "created_by_user_id": str(chat_session.created_by_user_id),
            "project_id": str(chat_session.project_id) if chat_session.project_id else None,
            "title": chat_session.title,
            "mode": chat_session.mode,
            "status": chat_session.status,
            "created_at": chat_session.created_at.isoformat(),
            "updated_at": chat_session.updated_at.isoformat(),
            "archived_at": chat_session.archived_at.isoformat()
            if chat_session.archived_at is not None
            else None,
        }

    def _message_dict(self, message: ChatMessage) -> dict[str, Any]:
        return {
            "id": str(message.id),
            "chat_session_id": str(message.chat_session_id),
            "sequence": message.sequence,
            "role": message.role,
            "content": message.content,
            "author_user_id": str(message.author_user_id) if message.author_user_id else None,
            "created_at": message.created_at.isoformat(),
        }

    def _credential_dict(self, credential: AuthCredential) -> dict[str, Any]:
        return {
            "id": str(credential.id),
            "user_id": str(credential.user_id),
            "provider": credential.provider,
            "provider_account_id": credential.provider_account_id,
            "email_normalized": credential.email_normalized,
            "password_hash": credential.password_hash,
            "created_at": credential.created_at.isoformat(),
            "updated_at": credential.updated_at.isoformat(),
        }
