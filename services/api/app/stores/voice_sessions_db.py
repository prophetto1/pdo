"""Durable Voice Session and digest-only offer authority."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
import hmac
import threading
import uuid
from typing import Literal, Protocol

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    Uuid,
    select,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.stores.agent_definitions_db import AgentDefinition
from app.stores.base import Base
from app.stores.identity_db import ChatSession
from app.stores.runtime_invocations_db import AgentRuntimeSession
from app.stores.voice_profiles_db import VoiceProfileRecord


VoiceSessionState = Literal[
    "awaiting_offer",
    "connecting",
    "active",
    "reconnecting",
    "stopped",
    "failed",
]
ACTIVE_VOICE_SESSION_STATES = frozenset({"awaiting_offer", "connecting", "active", "reconnecting"})
TERMINAL_VOICE_SESSION_STATES = frozenset({"stopped", "failed"})


def _validate_terminal_reason(value: str) -> None:
    if not value.startswith("voice.") or len(value) > 120:
        raise ValueError("terminal voice session requires a safe reason")


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _now() -> datetime:
    return datetime.now(UTC)


class DurableVoiceSessionError(RuntimeError):
    pass


class DurableVoiceSessionNotFoundError(DurableVoiceSessionError):
    pass


class DurableVoiceSessionConflictError(DurableVoiceSessionError):
    pass


class DurableVoiceSessionVersionError(DurableVoiceSessionError):
    def __init__(self, current_revision: int | None) -> None:
        super().__init__("voice session revision is stale")
        self.current_revision = current_revision


class DurableVoiceOfferError(DurableVoiceSessionError):
    pass


@dataclass(frozen=True, slots=True)
class DurableVoiceSession:
    public_id: str
    organization_id: str
    project_id: str
    agent_public_id: str
    parent_chat_session_id: str
    room_session_hash: str
    runtime_session_public_id: str
    profile_public_id: str
    profile_revision: int
    transcription_assignment_revision: int
    response_assignment_revision: int
    synthesis_assignment_revision: int
    transcription_readiness_revision: str
    response_readiness_revision: str
    synthesis_readiness_revision: str
    catalog_composition_revision: str
    runtime_revision: str
    revision: int
    state: VoiceSessionState
    reconnect_episode_count: int
    safe_terminal_reason: str | None
    created_by_user_id: str
    created_at: datetime
    updated_at: datetime
    last_acknowledged_room_cursor: str | None = None
    reconnect_deadline_at: datetime | None = None
    connecting_at: datetime | None = None
    active_at: datetime | None = None
    reconnecting_at: datetime | None = None
    stopped_at: datetime | None = None
    failed_at: datetime | None = None

    def __post_init__(self) -> None:
        if (
            min(
                self.profile_revision,
                self.transcription_assignment_revision,
                self.response_assignment_revision,
                self.synthesis_assignment_revision,
                self.revision,
            )
            <= 0
        ):
            raise ValueError("voice session revisions must be positive")
        if self.reconnect_episode_count not in {0, 1}:
            raise ValueError("voice session permits at most one reconnect episode")
        if self.state in TERMINAL_VOICE_SESSION_STATES:
            if self.safe_terminal_reason is None or not self.safe_terminal_reason.startswith(
                "voice."
            ):
                raise ValueError("terminal voice session requires a safe reason")
        elif self.safe_terminal_reason is not None:
            raise ValueError("non-terminal voice session cannot have a terminal reason")
        for value in (
            self.transcription_readiness_revision,
            self.response_readiness_revision,
            self.synthesis_readiness_revision,
            self.catalog_composition_revision,
            self.runtime_revision,
        ):
            if not value.strip() or len(value) > 256:
                raise ValueError("voice session revision binding is invalid")
        if self.last_acknowledged_room_cursor is not None and not (
            1 <= len(self.last_acknowledged_room_cursor) <= 160
        ):
            raise ValueError("voice room cursor is invalid")


@dataclass(frozen=True, slots=True)
class DurableVoiceOffer:
    voice_session_public_id: str
    voice_session_revision: int
    token_digest: bytes
    authenticated_user_id: str
    session_hash: str
    expires_at: datetime
    created_at: datetime
    consumed_at: datetime | None = None
    replaced_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.voice_session_revision <= 0:
            raise ValueError("voice offer revision must be positive")
        if len(self.token_digest) != 32:
            raise ValueError("voice offer stores only a SHA-256 digest")
        if self.expires_at <= self.created_at:
            raise ValueError("voice offer expiry must follow creation")
        if self.consumed_at is not None and self.replaced_at is not None:
            raise ValueError("voice offer cannot be both consumed and replaced")


class VoiceSessionStore(Protocol):
    def terminalize_orphaned_sessions(
        self,
        *,
        safe_terminal_reason: str = "voice.runtime_restarted",
    ) -> int: ...

    def create_with_offer(
        self,
        session: DurableVoiceSession,
        offer: DurableVoiceOffer,
    ) -> DurableVoiceSession: ...

    def get(
        self,
        organization_id: str,
        project_id: str,
        parent_chat_session_id: str,
        public_id: str,
    ) -> DurableVoiceSession | None: ...

    def transition(
        self,
        public_id: str,
        *,
        expected_revision: int,
        state: VoiceSessionState,
        safe_terminal_reason: str | None = None,
        reconnect_episode_count: int | None = None,
        last_acknowledged_room_cursor: str | None = None,
        reconnect_deadline_at: datetime | None = None,
    ) -> DurableVoiceSession: ...

    def consume_offer(
        self,
        public_id: str,
        *,
        voice_session_revision: int,
        supplied_token_digest: bytes,
        authenticated_user_id: str,
        session_hash: str,
        consumed_at: datetime,
    ) -> DurableVoiceOffer: ...

    def replace_offer(
        self,
        public_id: str,
        offer: DurableVoiceOffer,
        *,
        replaced_at: datetime,
    ) -> DurableVoiceOffer: ...

    def has_active_profile(self, organization_id: str, profile_public_id: str) -> bool: ...


_ALLOWED_TRANSITIONS: dict[VoiceSessionState, frozenset[VoiceSessionState]] = {
    "awaiting_offer": frozenset({"connecting", "stopped", "failed"}),
    "connecting": frozenset({"active", "stopped", "failed"}),
    "active": frozenset({"reconnecting", "stopped", "failed"}),
    "reconnecting": frozenset({"connecting", "active", "stopped", "failed"}),
    "stopped": frozenset(),
    "failed": frozenset(),
}


def _transitioned(
    current: DurableVoiceSession,
    *,
    state: VoiceSessionState,
    safe_terminal_reason: str | None,
    reconnect_episode_count: int | None,
    last_acknowledged_room_cursor: str | None,
    reconnect_deadline_at: datetime | None,
    now: datetime,
) -> DurableVoiceSession:
    if state not in _ALLOWED_TRANSITIONS[current.state]:
        raise DurableVoiceSessionConflictError("voice session transition is invalid")
    count = (
        current.reconnect_episode_count
        if reconnect_episode_count is None
        else reconnect_episode_count
    )
    if state != "reconnecting" and count != current.reconnect_episode_count:
        raise DurableVoiceSessionConflictError(
            "reconnect episode can change only when reconnecting"
        )
    if state == "reconnecting" and count != current.reconnect_episode_count + 1:
        raise DurableVoiceSessionConflictError("reconnect episode was not incremented")
    if state == "reconnecting" and (
        last_acknowledged_room_cursor is None
        or not 1 <= len(last_acknowledged_room_cursor) <= 160
        or reconnect_deadline_at is None
        or reconnect_deadline_at <= now
    ):
        raise DurableVoiceSessionConflictError("reconnect binding is invalid")
    timestamps: dict[str, datetime | None] = {}
    if state == "connecting":
        timestamps["connecting_at"] = now
    elif state == "active":
        timestamps["active_at"] = now
    elif state == "reconnecting":
        timestamps["reconnecting_at"] = now
    elif state == "stopped":
        timestamps["stopped_at"] = now
    elif state == "failed":
        timestamps["failed_at"] = now
    return replace(
        current,
        state=state,
        revision=current.revision + 1,
        reconnect_episode_count=count,
        safe_terminal_reason=safe_terminal_reason,
        updated_at=now,
        last_acknowledged_room_cursor=(
            last_acknowledged_room_cursor
            if state == "reconnecting"
            else current.last_acknowledged_room_cursor
        ),
        reconnect_deadline_at=(
            reconnect_deadline_at
            if state == "reconnecting"
            else (
                None if state in {"active", "stopped", "failed"} else current.reconnect_deadline_at
            )
        ),
        **timestamps,
    )


class InMemoryVoiceSessionStore:
    """Deterministic fake with the same uniqueness and digest semantics as PostgreSQL."""

    def __init__(self) -> None:
        self._sessions: dict[str, DurableVoiceSession] = {}
        self._offers: list[DurableVoiceOffer] = []
        self._lock = threading.RLock()

    def terminalize_orphaned_sessions(
        self,
        *,
        safe_terminal_reason: str = "voice.runtime_restarted",
    ) -> int:
        _validate_terminal_reason(safe_terminal_reason)
        with self._lock:
            now = _now()
            orphaned_ids: set[str] = set()
            for public_id, current in tuple(self._sessions.items()):
                if current.state not in ACTIVE_VOICE_SESSION_STATES:
                    continue
                self._sessions[public_id] = _transitioned(
                    current,
                    state="failed",
                    safe_terminal_reason=safe_terminal_reason,
                    reconnect_episode_count=None,
                    last_acknowledged_room_cursor=None,
                    reconnect_deadline_at=None,
                    now=now,
                )
                orphaned_ids.add(public_id)
            if orphaned_ids:
                self._offers = [
                    (
                        replace(offer, replaced_at=now)
                        if offer.voice_session_public_id in orphaned_ids
                        and offer.consumed_at is None
                        and offer.replaced_at is None
                        else offer
                    )
                    for offer in self._offers
                ]
            return len(orphaned_ids)

    def create_with_offer(
        self,
        session: DurableVoiceSession,
        offer: DurableVoiceOffer,
    ) -> DurableVoiceSession:
        if offer.voice_session_public_id != session.public_id or (
            offer.voice_session_revision != session.revision
        ):
            raise DurableVoiceOfferError("voice offer does not match the session revision")
        with self._lock:
            if session.public_id in self._sessions:
                raise DurableVoiceSessionConflictError("voice session already exists")
            if any(
                value.runtime_session_public_id == session.runtime_session_public_id
                and value.state in ACTIVE_VOICE_SESSION_STATES
                for value in self._sessions.values()
            ):
                raise DurableVoiceSessionConflictError("runtime session already has active voice")
            self._sessions[session.public_id] = session
            self._offers.append(offer)
            return session

    def get(
        self,
        organization_id: str,
        project_id: str,
        parent_chat_session_id: str,
        public_id: str,
    ) -> DurableVoiceSession | None:
        with self._lock:
            value = self._sessions.get(public_id)
            if value is None or (
                value.organization_id != organization_id
                or value.project_id != project_id
                or value.parent_chat_session_id != parent_chat_session_id
            ):
                return None
            return value

    def transition(
        self,
        public_id: str,
        *,
        expected_revision: int,
        state: VoiceSessionState,
        safe_terminal_reason: str | None = None,
        reconnect_episode_count: int | None = None,
        last_acknowledged_room_cursor: str | None = None,
        reconnect_deadline_at: datetime | None = None,
    ) -> DurableVoiceSession:
        with self._lock:
            current = self._sessions.get(public_id)
            if current is None:
                raise DurableVoiceSessionNotFoundError("voice session is unavailable")
            if current.revision != expected_revision:
                raise DurableVoiceSessionVersionError(current.revision)
            updated = _transitioned(
                current,
                state=state,
                safe_terminal_reason=safe_terminal_reason,
                reconnect_episode_count=reconnect_episode_count,
                last_acknowledged_room_cursor=last_acknowledged_room_cursor,
                reconnect_deadline_at=reconnect_deadline_at,
                now=_now(),
            )
            self._sessions[public_id] = updated
            return updated

    def consume_offer(
        self,
        public_id: str,
        *,
        voice_session_revision: int,
        supplied_token_digest: bytes,
        authenticated_user_id: str,
        session_hash: str,
        consumed_at: datetime,
    ) -> DurableVoiceOffer:
        with self._lock:
            for index, value in enumerate(self._offers):
                if (
                    value.voice_session_public_id == public_id
                    and value.voice_session_revision == voice_session_revision
                    and value.consumed_at is None
                    and value.replaced_at is None
                ):
                    if consumed_at >= value.expires_at:
                        raise DurableVoiceOfferError("voice offer expired")
                    if (
                        value.authenticated_user_id != authenticated_user_id
                        or value.session_hash != session_hash
                        or not hmac.compare_digest(value.token_digest, supplied_token_digest)
                    ):
                        raise DurableVoiceOfferError("voice offer invalid")
                    consumed = replace(value, consumed_at=consumed_at)
                    self._offers[index] = consumed
                    return consumed
            raise DurableVoiceOfferError("voice offer is unavailable")

    def replace_offer(
        self,
        public_id: str,
        offer: DurableVoiceOffer,
        *,
        replaced_at: datetime,
    ) -> DurableVoiceOffer:
        with self._lock:
            current = self._sessions.get(public_id)
            if (
                current is None
                or offer.voice_session_public_id != public_id
                or offer.voice_session_revision != current.revision
            ):
                raise DurableVoiceOfferError("replacement offer session mismatch")
            for index, value in enumerate(self._offers):
                if (
                    value.voice_session_public_id == public_id
                    and value.consumed_at is None
                    and value.replaced_at is None
                ):
                    self._offers[index] = replace(value, replaced_at=replaced_at)
            if any(
                value.voice_session_public_id == public_id
                and value.voice_session_revision == offer.voice_session_revision
                and value.consumed_at is None
                and value.replaced_at is None
                for value in self._offers
            ):
                raise DurableVoiceOfferError("replacement offer already exists")
            self._offers.append(offer)
            return offer

    def has_active_profile(self, organization_id: str, profile_public_id: str) -> bool:
        with self._lock:
            return any(
                value.organization_id == organization_id
                and value.profile_public_id == profile_public_id
                and value.state in ACTIVE_VOICE_SESSION_STATES
                for value in self._sessions.values()
            )

    def offers_for(self, public_id: str) -> tuple[DurableVoiceOffer, ...]:
        with self._lock:
            return tuple(
                value for value in self._offers if value.voice_session_public_id == public_id
            )


class VoiceSessionRecord(Base):
    __tablename__ = "voice_sessions"
    __table_args__ = (
        UniqueConstraint("public_id", name="uq_voice_sessions_public_id"),
        ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_voice_sessions_project",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "project_id", "agent_public_id"],
            [
                "agent_definitions.organization_id",
                "agent_definitions.project_id",
                "agent_definitions.public_id",
            ],
            name="fk_voice_sessions_agent",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            [
                "parent_chat_session_id",
                "room_session_hash",
                "organization_id",
                "project_id",
            ],
            [
                "chat_sessions.id",
                "chat_sessions.session_hash",
                "chat_sessions.organization_id",
                "chat_sessions.project_id",
            ],
            name="fk_voice_sessions_room",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["runtime_session_id", "organization_id", "project_id", "parent_chat_session_id"],
            [
                "agent_runtime_sessions.id",
                "agent_runtime_sessions.organization_id",
                "agent_runtime_sessions.project_id",
                "agent_runtime_sessions.chat_session_id",
            ],
            name="fk_voice_sessions_runtime",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "profile_id"],
            ["voice_profiles.organization_id", "voice_profiles.id"],
            name="fk_voice_sessions_profile",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "profile_revision > 0 "
            "AND transcription_assignment_revision > 0 "
            "AND response_assignment_revision > 0 "
            "AND synthesis_assignment_revision > 0 "
            "AND revision > 0",
            name="ck_voice_sessions_positive_revisions",
        ),
        CheckConstraint(
            "state IN ('awaiting_offer', 'connecting', 'active', 'reconnecting', 'stopped', 'failed')",
            name="ck_voice_sessions_state",
        ),
        CheckConstraint(
            "reconnect_episode_count BETWEEN 0 AND 1",
            name="ck_voice_sessions_reconnect_count",
        ),
        CheckConstraint(
            "last_acknowledged_room_cursor IS NULL OR "
            "length(last_acknowledged_room_cursor) BETWEEN 1 AND 160",
            name="ck_voice_sessions_room_cursor",
        ),
        CheckConstraint(
            "safe_terminal_reason IS NULL OR safe_terminal_reason LIKE 'voice.%'",
            name="ck_voice_sessions_safe_terminal_reason",
        ),
        Index(
            "uq_voice_sessions_active_runtime",
            "runtime_session_id",
            unique=True,
            postgresql_where=text(
                "state IN ('awaiting_offer', 'connecting', 'active', 'reconnecting')"
            ),
        ),
        Index(
            "ix_voice_sessions_org_project_session",
            "organization_id",
            "project_id",
            "parent_chat_session_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(160), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    agent_public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    parent_chat_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    room_session_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    runtime_session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    profile_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    profile_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    transcription_assignment_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    response_assignment_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    synthesis_assignment_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    transcription_readiness_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    response_readiness_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    synthesis_readiness_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    catalog_composition_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    runtime_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    reconnect_episode_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_acknowledged_room_cursor: Mapped[str | None] = mapped_column(String(160), nullable=True)
    reconnect_deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    safe_terminal_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    connecting_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    active_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reconnecting_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class VoiceSessionOfferRecord(Base):
    __tablename__ = "voice_session_offers"
    __table_args__ = (
        CheckConstraint(
            "voice_session_revision > 0",
            name="ck_voice_session_offers_revision",
        ),
        CheckConstraint(
            "octet_length(token_digest) = 32",
            name="ck_voice_session_offers_digest",
        ),
        CheckConstraint("expires_at > created_at", name="ck_voice_session_offers_expiry"),
        CheckConstraint(
            "consumed_at IS NULL OR replaced_at IS NULL",
            name="ck_voice_session_offers_terminal",
        ),
        Index(
            "uq_voice_session_offers_live_revision",
            "voice_session_id",
            "voice_session_revision",
            unique=True,
            postgresql_where=text("consumed_at IS NULL AND replaced_at IS NULL"),
        ),
        Index(
            "ix_voice_session_offers_expiry",
            "expires_at",
            postgresql_where=text("consumed_at IS NULL AND replaced_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    voice_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("voice_sessions.id", ondelete="CASCADE"), nullable=False
    )
    voice_session_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    token_digest: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    authenticated_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    session_hash: Mapped[str] = mapped_column(
        String(80), ForeignKey("chat_sessions.session_hash", ondelete="RESTRICT"), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    replaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SqlAlchemyVoiceSessionStore:
    def __init__(self, database_url: str | Engine):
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

    def _session(self) -> Session:
        return self._sessions()

    def terminalize_orphaned_sessions(
        self,
        *,
        safe_terminal_reason: str = "voice.runtime_restarted",
    ) -> int:
        _validate_terminal_reason(safe_terminal_reason)
        with self._lock, self._session() as session:
            orphaned = session.scalars(
                select(VoiceSessionRecord)
                .where(VoiceSessionRecord.state.in_(ACTIVE_VOICE_SESSION_STATES))
                .with_for_update()
            ).all()
            if not orphaned:
                return 0
            now = _now()
            orphaned_ids = [row.id for row in orphaned]
            live_offers = session.scalars(
                select(VoiceSessionOfferRecord)
                .where(
                    VoiceSessionOfferRecord.voice_session_id.in_(orphaned_ids),
                    VoiceSessionOfferRecord.consumed_at.is_(None),
                    VoiceSessionOfferRecord.replaced_at.is_(None),
                )
                .with_for_update()
            ).all()
            for row in orphaned:
                row.state = "failed"
                row.revision += 1
                row.safe_terminal_reason = safe_terminal_reason
                row.reconnect_deadline_at = None
                row.updated_at = now
                row.failed_at = now
            for offer in live_offers:
                offer.replaced_at = now
            session.commit()
            return len(orphaned)

    def create_with_offer(
        self,
        value: DurableVoiceSession,
        offer: DurableVoiceOffer,
    ) -> DurableVoiceSession:
        if offer.voice_session_public_id != value.public_id or (
            offer.voice_session_revision != value.revision
        ):
            raise DurableVoiceOfferError("voice offer does not match the session revision")
        with self._lock, self._session() as session:
            dependencies = self._dependencies(session, value)
            row = VoiceSessionRecord(
                id=uuid.uuid4(),
                public_id=value.public_id,
                organization_id=_uuid(value.organization_id),
                project_id=_uuid(value.project_id),
                agent_public_id=value.agent_public_id,
                parent_chat_session_id=dependencies["chat"].id,
                room_session_hash=value.room_session_hash,
                runtime_session_id=dependencies["runtime"].id,
                profile_id=dependencies["profile"].id,
            )
            self._apply_session(row, value)
            session.add(row)
            session.flush()
            session.add(self._offer_row(row, offer))
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise DurableVoiceSessionConflictError(
                    "runtime session already has active voice"
                ) from error
            return self._domain(session, row)

    def get(
        self,
        organization_id: str,
        project_id: str,
        parent_chat_session_id: str,
        public_id: str,
    ) -> DurableVoiceSession | None:
        with self._lock, self._session() as session:
            row = session.scalar(
                select(VoiceSessionRecord).where(
                    VoiceSessionRecord.organization_id == _uuid(organization_id),
                    VoiceSessionRecord.project_id == _uuid(project_id),
                    VoiceSessionRecord.parent_chat_session_id == _uuid(parent_chat_session_id),
                    VoiceSessionRecord.public_id == public_id,
                )
            )
            return self._domain(session, row) if row is not None else None

    def transition(
        self,
        public_id: str,
        *,
        expected_revision: int,
        state: VoiceSessionState,
        safe_terminal_reason: str | None = None,
        reconnect_episode_count: int | None = None,
        last_acknowledged_room_cursor: str | None = None,
        reconnect_deadline_at: datetime | None = None,
    ) -> DurableVoiceSession:
        with self._lock, self._session() as session:
            row = session.scalar(
                select(VoiceSessionRecord)
                .where(VoiceSessionRecord.public_id == public_id)
                .with_for_update()
            )
            if row is None:
                raise DurableVoiceSessionNotFoundError("voice session is unavailable")
            current = self._domain(session, row)
            if current.revision != expected_revision:
                raise DurableVoiceSessionVersionError(current.revision)
            updated = _transitioned(
                current,
                state=state,
                safe_terminal_reason=safe_terminal_reason,
                reconnect_episode_count=reconnect_episode_count,
                last_acknowledged_room_cursor=last_acknowledged_room_cursor,
                reconnect_deadline_at=reconnect_deadline_at,
                now=_now(),
            )
            self._apply_session(row, updated)
            session.commit()
            return self._domain(session, row)

    def consume_offer(
        self,
        public_id: str,
        *,
        voice_session_revision: int,
        supplied_token_digest: bytes,
        authenticated_user_id: str,
        session_hash: str,
        consumed_at: datetime,
    ) -> DurableVoiceOffer:
        with self._lock, self._session() as session:
            voice_session = session.scalar(
                select(VoiceSessionRecord).where(VoiceSessionRecord.public_id == public_id)
            )
            if voice_session is None:
                raise DurableVoiceOfferError("voice offer is unavailable")
            row = session.scalar(
                select(VoiceSessionOfferRecord)
                .where(
                    VoiceSessionOfferRecord.voice_session_id == voice_session.id,
                    VoiceSessionOfferRecord.voice_session_revision == voice_session_revision,
                    VoiceSessionOfferRecord.consumed_at.is_(None),
                    VoiceSessionOfferRecord.replaced_at.is_(None),
                )
                .with_for_update()
            )
            if row is None or consumed_at >= row.expires_at:
                raise DurableVoiceOfferError("voice offer expired or unavailable")
            if (
                row.authenticated_user_id != _uuid(authenticated_user_id)
                or row.session_hash != session_hash
                or not hmac.compare_digest(bytes(row.token_digest), supplied_token_digest)
            ):
                raise DurableVoiceOfferError("voice offer invalid")
            row.consumed_at = consumed_at
            session.commit()
            return self._offer_domain(voice_session, row)

    def replace_offer(
        self,
        public_id: str,
        offer: DurableVoiceOffer,
        *,
        replaced_at: datetime,
    ) -> DurableVoiceOffer:
        with self._lock, self._session() as session:
            voice_session = session.scalar(
                select(VoiceSessionRecord)
                .where(VoiceSessionRecord.public_id == public_id)
                .with_for_update()
            )
            if (
                voice_session is None
                or offer.voice_session_public_id != public_id
                or offer.voice_session_revision != voice_session.revision
            ):
                raise DurableVoiceOfferError("replacement offer session mismatch")
            live = session.scalars(
                select(VoiceSessionOfferRecord)
                .where(
                    VoiceSessionOfferRecord.voice_session_id == voice_session.id,
                    VoiceSessionOfferRecord.consumed_at.is_(None),
                    VoiceSessionOfferRecord.replaced_at.is_(None),
                )
                .with_for_update()
            ).all()
            for row in live:
                row.replaced_at = replaced_at
            created = self._offer_row(voice_session, offer)
            session.add(created)
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise DurableVoiceOfferError("replacement offer already exists") from error
            return self._offer_domain(voice_session, created)

    def has_active_profile(self, organization_id: str, profile_public_id: str) -> bool:
        with self._lock, self._session() as session:
            profile = session.scalar(
                select(VoiceProfileRecord).where(
                    VoiceProfileRecord.organization_id == _uuid(organization_id),
                    VoiceProfileRecord.public_id == profile_public_id,
                )
            )
            if profile is None:
                return False
            return (
                session.scalar(
                    select(VoiceSessionRecord.id)
                    .where(
                        VoiceSessionRecord.organization_id == _uuid(organization_id),
                        VoiceSessionRecord.profile_id == profile.id,
                        VoiceSessionRecord.state.in_(ACTIVE_VOICE_SESSION_STATES),
                    )
                    .limit(1)
                )
                is not None
            )

    @staticmethod
    def _dependencies(
        session: Session,
        value: DurableVoiceSession,
    ) -> dict[str, object]:
        organization_id = _uuid(value.organization_id)
        project_id = _uuid(value.project_id)
        chat = session.scalar(
            select(ChatSession).where(
                ChatSession.id == _uuid(value.parent_chat_session_id),
                ChatSession.organization_id == organization_id,
                ChatSession.project_id == project_id,
                ChatSession.session_hash == value.room_session_hash,
            )
        )
        runtime = session.scalar(
            select(AgentRuntimeSession).where(
                AgentRuntimeSession.public_id == value.runtime_session_public_id,
                AgentRuntimeSession.organization_id == organization_id,
                AgentRuntimeSession.project_id == project_id,
                AgentRuntimeSession.chat_session_id == _uuid(value.parent_chat_session_id),
                AgentRuntimeSession.actor_id == value.agent_public_id,
            )
        )
        agent = session.scalar(
            select(AgentDefinition).where(
                AgentDefinition.organization_id == organization_id,
                AgentDefinition.project_id == project_id,
                AgentDefinition.public_id == value.agent_public_id,
            )
        )
        profile = session.scalar(
            select(VoiceProfileRecord).where(
                VoiceProfileRecord.organization_id == organization_id,
                VoiceProfileRecord.public_id == value.profile_public_id,
                VoiceProfileRecord.revision == value.profile_revision,
            )
        )
        if chat is None or runtime is None or agent is None or profile is None:
            raise DurableVoiceSessionConflictError("voice session dependencies are unavailable")
        return {"chat": chat, "runtime": runtime, "agent": agent, "profile": profile}

    @staticmethod
    def _apply_session(row: VoiceSessionRecord, value: DurableVoiceSession) -> None:
        row.profile_revision = value.profile_revision
        row.transcription_assignment_revision = value.transcription_assignment_revision
        row.response_assignment_revision = value.response_assignment_revision
        row.synthesis_assignment_revision = value.synthesis_assignment_revision
        row.transcription_readiness_revision = value.transcription_readiness_revision
        row.response_readiness_revision = value.response_readiness_revision
        row.synthesis_readiness_revision = value.synthesis_readiness_revision
        row.catalog_composition_revision = value.catalog_composition_revision
        row.runtime_revision = value.runtime_revision
        row.revision = value.revision
        row.state = value.state
        row.reconnect_episode_count = value.reconnect_episode_count
        row.last_acknowledged_room_cursor = value.last_acknowledged_room_cursor
        row.reconnect_deadline_at = value.reconnect_deadline_at
        row.safe_terminal_reason = value.safe_terminal_reason
        row.created_by_user_id = _uuid(value.created_by_user_id)
        row.created_at = value.created_at
        row.updated_at = value.updated_at
        row.connecting_at = value.connecting_at
        row.active_at = value.active_at
        row.reconnecting_at = value.reconnecting_at
        row.stopped_at = value.stopped_at
        row.failed_at = value.failed_at

    @staticmethod
    def _offer_row(
        session: VoiceSessionRecord,
        value: DurableVoiceOffer,
    ) -> VoiceSessionOfferRecord:
        return VoiceSessionOfferRecord(
            id=uuid.uuid4(),
            voice_session_id=session.id,
            voice_session_revision=value.voice_session_revision,
            token_digest=value.token_digest,
            authenticated_user_id=_uuid(value.authenticated_user_id),
            session_hash=value.session_hash,
            expires_at=value.expires_at,
            consumed_at=value.consumed_at,
            replaced_at=value.replaced_at,
            created_at=value.created_at,
        )

    @staticmethod
    def _domain(session: Session, row: VoiceSessionRecord) -> DurableVoiceSession:
        runtime = session.get(AgentRuntimeSession, row.runtime_session_id)
        profile = session.get(VoiceProfileRecord, row.profile_id)
        if runtime is None or profile is None:
            raise RuntimeError("voice session references unavailable state")
        return DurableVoiceSession(
            public_id=row.public_id,
            organization_id=str(row.organization_id),
            project_id=str(row.project_id),
            agent_public_id=row.agent_public_id,
            parent_chat_session_id=str(row.parent_chat_session_id),
            room_session_hash=row.room_session_hash,
            runtime_session_public_id=runtime.public_id,
            profile_public_id=profile.public_id,
            profile_revision=row.profile_revision,
            transcription_assignment_revision=row.transcription_assignment_revision,
            response_assignment_revision=row.response_assignment_revision,
            synthesis_assignment_revision=row.synthesis_assignment_revision,
            transcription_readiness_revision=row.transcription_readiness_revision,
            response_readiness_revision=row.response_readiness_revision,
            synthesis_readiness_revision=row.synthesis_readiness_revision,
            catalog_composition_revision=row.catalog_composition_revision,
            runtime_revision=row.runtime_revision,
            revision=row.revision,
            state=row.state,  # type: ignore[arg-type]
            reconnect_episode_count=row.reconnect_episode_count,
            last_acknowledged_room_cursor=row.last_acknowledged_room_cursor,
            reconnect_deadline_at=row.reconnect_deadline_at,
            safe_terminal_reason=row.safe_terminal_reason,
            created_by_user_id=str(row.created_by_user_id),
            created_at=row.created_at,
            updated_at=row.updated_at,
            connecting_at=row.connecting_at,
            active_at=row.active_at,
            reconnecting_at=row.reconnecting_at,
            stopped_at=row.stopped_at,
            failed_at=row.failed_at,
        )

    @staticmethod
    def _offer_domain(
        session: VoiceSessionRecord,
        row: VoiceSessionOfferRecord,
    ) -> DurableVoiceOffer:
        return DurableVoiceOffer(
            voice_session_public_id=session.public_id,
            voice_session_revision=row.voice_session_revision,
            token_digest=bytes(row.token_digest),
            authenticated_user_id=str(row.authenticated_user_id),
            session_hash=row.session_hash,
            expires_at=row.expires_at,
            created_at=row.created_at,
            consumed_at=row.consumed_at,
            replaced_at=row.replaced_at,
        )
