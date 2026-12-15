"""PostgreSQL authority for Voice Profiles, defaults, and append-only evidence."""

from __future__ import annotations

import threading
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.database import create_database_engine, normalize_database_url
from app.schemas.organization_voice import VoiceProfileBehaviorV1
from app.stores.base import Base
from app.stores.service_role_assignments_db import ServiceRoleAssignmentRecord
from app.voice_profiles import (
    VoiceDefaultVersionError,
    VoiceProfile,
    VoiceProfileConflictError,
    VoiceProfileDefault,
    VoiceProfileInUseError,
    VoiceProfileVerification,
    VoiceProfileVersionError,
    VoiceRoleSnapshot,
    VoiceVerificationMeasurements,
)


def _uuid(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


class VoiceProfileRecord(Base):
    __tablename__ = "voice_profiles"
    __table_args__ = (
        UniqueConstraint("public_id", name="uq_voice_profiles_public_id"),
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_voice_profiles_organization_id",
        ),
        UniqueConstraint(
            "organization_id",
            "name",
            name="uq_voice_profiles_organization_name",
        ),
        ForeignKeyConstraint(
            ["organization_id", "transcription_role_id"],
            [
                "organization_service_role_assignments.organization_id",
                "organization_service_role_assignments.role_id",
            ],
            name="fk_voice_profiles_transcription_assignment",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "response_role_id"],
            [
                "organization_service_role_assignments.organization_id",
                "organization_service_role_assignments.role_id",
            ],
            name="fk_voice_profiles_response_assignment",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "synthesis_role_id"],
            [
                "organization_service_role_assignments.organization_id",
                "organization_service_role_assignments.role_id",
            ],
            name="fk_voice_profiles_synthesis_assignment",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "transcription_role_id = 'voice.transcription' "
            "AND response_role_id = 'voice.response' "
            "AND synthesis_role_id = 'voice.synthesis'",
            name="ck_voice_profiles_fixed_roles",
        ),
        CheckConstraint(
            "transcription_assignment_revision > 0 "
            "AND response_assignment_revision > 0 "
            "AND synthesis_assignment_revision > 0 "
            "AND revision > 0",
            name="ck_voice_profiles_positive_revisions",
        ),
        CheckConstraint("speech_language = 'en'", name="ck_voice_profiles_language"),
        CheckConstraint(
            "(greeting_mode = 'none' AND greeting_text IS NULL) OR "
            "(greeting_mode = 'literal' AND length(greeting_text) BETWEEN 1 AND 500)",
            name="ck_voice_profiles_greeting",
        ),
        CheckConstraint(
            "vad_threshold BETWEEN 0.1 AND 0.95 "
            "AND vad_start_secs BETWEEN 0.05 AND 2.0 "
            "AND vad_stop_secs BETWEEN 0.1 AND 5.0 "
            "AND turn_stop_secs BETWEEN 0.2 AND 8.0 "
            "AND max_utterance_secs BETWEEN 5 AND 180 "
            "AND playback_gain BETWEEN 0.0 AND 1.0",
            name="ck_voice_profiles_behavior_ranges",
        ),
        CheckConstraint(
            "turn_strategy IN ('smart_turn_v3', 'vad_only')",
            name="ck_voice_profiles_turn_strategy",
        ),
        CheckConstraint(
            "orb_theme IN ('bars', 'circle', 'cloud')",
            name="ck_voice_profiles_orb_theme",
        ),
        Index(
            "ix_voice_profiles_organization_enabled_name",
            "organization_id",
            "enabled",
            "name",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(160), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    transcription_role_id: Mapped[str] = mapped_column(
        String(120), nullable=False, default="voice.transcription"
    )
    transcription_assignment_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    response_role_id: Mapped[str] = mapped_column(
        String(120), nullable=False, default="voice.response"
    )
    response_assignment_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    synthesis_role_id: Mapped[str] = mapped_column(
        String(120), nullable=False, default="voice.synthesis"
    )
    synthesis_assignment_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    speech_language: Mapped[str] = mapped_column(String(16), nullable=False)
    greeting_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    greeting_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    interruption_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    vad_threshold: Mapped[float] = mapped_column(Float, nullable=False)
    vad_start_secs: Mapped[float] = mapped_column(Float, nullable=False)
    vad_stop_secs: Mapped[float] = mapped_column(Float, nullable=False)
    turn_strategy: Mapped[str] = mapped_column(String(32), nullable=False)
    turn_stop_secs: Mapped[float] = mapped_column(Float, nullable=False)
    max_utterance_secs: Mapped[int] = mapped_column(Integer, nullable=False)
    echo_cancellation: Mapped[bool] = mapped_column(Boolean, nullable=False)
    noise_suppression: Mapped[bool] = mapped_column(Boolean, nullable=False)
    auto_gain_control: Mapped[bool] = mapped_column(Boolean, nullable=False)
    playback_gain: Mapped[float] = mapped_column(Float, nullable=False)
    show_interim_transcript: Mapped[bool] = mapped_column(Boolean, nullable=False)
    orb_theme: Mapped[str] = mapped_column(String(16), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)


class OrganizationVoiceDefaultRecord(Base):
    __tablename__ = "organization_voice_defaults"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "profile_id"],
            ["voice_profiles.organization_id", "voice_profiles.id"],
            name="fk_organization_voice_defaults_profile",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "profile_revision > 0 AND revision > 0",
            name="ck_organization_voice_defaults_revisions",
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    profile_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    profile_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    updated_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)


class VoiceProfileVerificationRecord(Base):
    __tablename__ = "voice_profile_verifications"
    __table_args__ = (
        UniqueConstraint("public_id", name="uq_voice_profile_verifications_public_id"),
        ForeignKeyConstraint(
            ["organization_id", "profile_id"],
            ["voice_profiles.organization_id", "voice_profiles.id"],
            name="fk_voice_profile_verifications_profile",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "profile_revision > 0 "
            "AND transcription_assignment_revision > 0 "
            "AND response_assignment_revision > 0 "
            "AND synthesis_assignment_revision > 0 "
            "AND verification_version > 0",
            name="ck_voice_profile_verifications_revisions",
        ),
        CheckConstraint(
            "verification_kind = 'whole_profile'",
            name="ck_voice_profile_verifications_kind",
        ),
        CheckConstraint(
            "first_transcript_latency_ms BETWEEN 0 AND 120000 "
            "AND first_audio_latency_ms BETWEEN 0 AND 120000 "
            "AND cancellation_latency_ms BETWEEN 0 AND 30000 "
            "AND session_affinity_turns BETWEEN 0 AND 1000",
            name="ck_voice_profile_verifications_measurements",
        ),
        CheckConstraint(
            "(passed AND safe_reason IS NULL) OR (NOT passed AND safe_reason LIKE 'voice.%')",
            name="ck_voice_profile_verifications_result",
        ),
        Index(
            "ix_voice_profile_verifications_profile_created",
            "organization_id",
            "profile_id",
            "created_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=uuid.uuid4)
    public_id: Mapped[str] = mapped_column(String(160), nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    profile_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    profile_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    transcription_definition_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    transcription_assignment_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    transcription_readiness_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    transcription_adapter_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    transcription_runtime_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    response_definition_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    response_assignment_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    response_readiness_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    response_adapter_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    response_runtime_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    synthesis_definition_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    synthesis_assignment_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    synthesis_readiness_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    synthesis_adapter_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    synthesis_runtime_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    catalog_composition_revision: Mapped[str] = mapped_column(String(256), nullable=False)
    verification_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    verification_version: Mapped[int] = mapped_column(Integer, nullable=False)
    first_transcript_latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    first_audio_latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    cancellation_latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    session_affinity_turns: Mapped[int] = mapped_column(Integer, nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    safe_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)


class SqlAlchemyVoiceProfileStore:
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

    def list(self, organization_id: str) -> tuple[VoiceProfile, ...]:
        with self._lock, self._session() as session:
            rows = session.scalars(
                select(VoiceProfileRecord)
                .where(VoiceProfileRecord.organization_id == _uuid(organization_id))
                .order_by(VoiceProfileRecord.name, VoiceProfileRecord.public_id)
            ).all()
            return tuple(self._profile_domain(row) for row in rows)

    def get(self, organization_id: str, public_id: str) -> VoiceProfile | None:
        with self._lock, self._session() as session:
            row = self._profile_row(session, organization_id, public_id)
            return self._profile_domain(row) if row is not None else None

    def compare_and_set(
        self,
        profile: VoiceProfile,
        *,
        expected_revision: int,
    ) -> VoiceProfile:
        organization_id = _uuid(profile.organization_id)
        with self._lock, self._session() as session:
            row = session.scalar(
                select(VoiceProfileRecord)
                .where(
                    VoiceProfileRecord.organization_id == organization_id,
                    VoiceProfileRecord.public_id == profile.public_id,
                )
                .with_for_update()
            )
            current_revision = row.revision if row is not None else 0
            if current_revision != expected_revision:
                raise VoiceProfileVersionError(row.revision if row is not None else None)
            self._require_assignments(session, profile)
            if row is None:
                row = VoiceProfileRecord(
                    id=uuid.uuid4(),
                    public_id=profile.public_id,
                    organization_id=organization_id,
                    created_by_user_id=_uuid(profile.created_by_user_id),
                    created_at=profile.created_at,
                )
                session.add(row)
            self._apply_profile(row, profile)
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise VoiceProfileConflictError(
                    "Voice Profile conflicts with current state"
                ) from error
            return self._profile_domain(row)

    def delete(
        self,
        organization_id: str,
        public_id: str,
        *,
        expected_revision: int,
    ) -> None:
        with self._lock, self._session() as session:
            row = session.scalar(
                select(VoiceProfileRecord)
                .where(
                    VoiceProfileRecord.organization_id == _uuid(organization_id),
                    VoiceProfileRecord.public_id == public_id,
                )
                .with_for_update()
            )
            if row is None or row.revision != expected_revision:
                raise VoiceProfileVersionError(row.revision if row is not None else None)
            session.delete(row)
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise VoiceProfileInUseError("Voice Profile has durable references") from error

    def get_default(self, organization_id: str) -> VoiceProfileDefault | None:
        with self._lock, self._session() as session:
            row = session.get(OrganizationVoiceDefaultRecord, _uuid(organization_id))
            if row is None:
                return None
            profile = session.get(VoiceProfileRecord, row.profile_id)
            if profile is None or profile.organization_id != row.organization_id:
                raise RuntimeError("Voice Profile default references unavailable state")
            return self._default_domain(row, profile)

    def compare_and_set_default(
        self,
        value: VoiceProfileDefault,
        *,
        expected_revision: int,
    ) -> VoiceProfileDefault:
        organization_id = _uuid(value.organization_id)
        with self._lock, self._session() as session:
            row = session.scalar(
                select(OrganizationVoiceDefaultRecord)
                .where(OrganizationVoiceDefaultRecord.organization_id == organization_id)
                .with_for_update()
            )
            current_revision = row.revision if row is not None else 0
            if current_revision != expected_revision:
                raise VoiceDefaultVersionError(row.revision if row is not None else None)
            profile = self._profile_row(
                session,
                value.organization_id,
                value.profile_public_id,
            )
            if profile is None or profile.revision != value.profile_revision:
                raise VoiceProfileVersionError(profile.revision if profile is not None else None)
            if row is None:
                row = OrganizationVoiceDefaultRecord(organization_id=organization_id)
                session.add(row)
            row.profile_id = profile.id
            row.profile_revision = value.profile_revision
            row.revision = value.revision
            row.updated_by_user_id = _uuid(value.updated_by_user_id)
            row.updated_at = value.updated_at
            session.commit()
            return self._default_domain(row, profile)

    def append_verification(
        self,
        value: VoiceProfileVerification,
    ) -> VoiceProfileVerification:
        with self._lock, self._session() as session:
            profile = self._profile_row(
                session,
                value.organization_id,
                value.profile_public_id,
            )
            if profile is None or profile.revision != value.profile_revision:
                raise VoiceProfileVersionError(profile.revision if profile is not None else None)
            snapshots = {snapshot.role_id: snapshot for snapshot in value.role_snapshots}
            row = VoiceProfileVerificationRecord(
                id=uuid.uuid4(),
                public_id=value.public_id,
                organization_id=_uuid(value.organization_id),
                profile_id=profile.id,
                profile_revision=value.profile_revision,
                catalog_composition_revision=value.role_snapshots[0].catalog_composition_revision,
                verification_kind=value.verification_kind,
                verification_version=value.verification_version,
                first_transcript_latency_ms=value.measurements.first_transcript_latency_ms,
                first_audio_latency_ms=value.measurements.first_audio_latency_ms,
                cancellation_latency_ms=value.measurements.cancellation_latency_ms,
                session_affinity_turns=value.measurements.session_affinity_turns,
                passed=value.measurements.passed,
                safe_reason=value.measurements.safe_reason,
                actor_user_id=_uuid(value.actor_user_id),
                created_at=value.created_at,
            )
            for prefix, role_id in (
                ("transcription", "voice.transcription"),
                ("response", "voice.response"),
                ("synthesis", "voice.synthesis"),
            ):
                snapshot = snapshots[role_id]
                setattr(row, f"{prefix}_definition_revision", snapshot.definition_revision)
                setattr(row, f"{prefix}_assignment_revision", snapshot.assignment_revision)
                setattr(row, f"{prefix}_readiness_revision", snapshot.readiness_revision)
                setattr(row, f"{prefix}_adapter_revision", snapshot.adapter_revision)
                setattr(row, f"{prefix}_runtime_revision", snapshot.runtime_revision)
            session.add(row)
            try:
                session.commit()
            except IntegrityError as error:
                session.rollback()
                raise VoiceProfileConflictError("Voice Profile verification conflicts") from error
            return self._verification_domain(row, profile)

    def latest_verification(
        self,
        organization_id: str,
        profile_public_id: str,
    ) -> VoiceProfileVerification | None:
        with self._lock, self._session() as session:
            profile = self._profile_row(session, organization_id, profile_public_id)
            if profile is None:
                return None
            row = session.scalar(
                select(VoiceProfileVerificationRecord)
                .where(
                    VoiceProfileVerificationRecord.organization_id == _uuid(organization_id),
                    VoiceProfileVerificationRecord.profile_id == profile.id,
                )
                .order_by(
                    VoiceProfileVerificationRecord.created_at.desc(),
                    VoiceProfileVerificationRecord.id.desc(),
                )
                .limit(1)
            )
            return self._verification_domain(row, profile) if row is not None else None

    @staticmethod
    def _profile_row(
        session: Session,
        organization_id: str,
        public_id: str,
    ) -> VoiceProfileRecord | None:
        return session.scalar(
            select(VoiceProfileRecord).where(
                VoiceProfileRecord.organization_id == _uuid(organization_id),
                VoiceProfileRecord.public_id == public_id,
            )
        )

    @staticmethod
    def _require_assignments(session: Session, profile: VoiceProfile) -> None:
        for role_id, revision in profile.assignment_versions.items():
            assignment = session.get(
                ServiceRoleAssignmentRecord,
                (_uuid(profile.organization_id), role_id),
            )
            if assignment is None or assignment.version != revision:
                raise VoiceProfileConflictError("Voice Profile assignment is unavailable or stale")

    @staticmethod
    def _apply_profile(row: VoiceProfileRecord, value: VoiceProfile) -> None:
        behavior = value.behavior
        row.name = value.name
        row.enabled = value.enabled
        row.transcription_role_id = "voice.transcription"
        row.transcription_assignment_revision = value.transcription_assignment_revision
        row.response_role_id = "voice.response"
        row.response_assignment_revision = value.response_assignment_revision
        row.synthesis_role_id = "voice.synthesis"
        row.synthesis_assignment_revision = value.synthesis_assignment_revision
        row.speech_language = behavior.speech_language
        row.greeting_mode = behavior.greeting_mode
        row.greeting_text = behavior.greeting_text
        row.interruption_enabled = behavior.interruption_enabled
        row.vad_threshold = behavior.vad_threshold
        row.vad_start_secs = behavior.vad_start_secs
        row.vad_stop_secs = behavior.vad_stop_secs
        row.turn_strategy = behavior.turn_strategy
        row.turn_stop_secs = behavior.turn_stop_secs
        row.max_utterance_secs = behavior.max_utterance_secs
        row.echo_cancellation = behavior.echo_cancellation
        row.noise_suppression = behavior.noise_suppression
        row.auto_gain_control = behavior.auto_gain_control
        row.playback_gain = behavior.playback_gain
        row.show_interim_transcript = behavior.show_interim_transcript
        row.orb_theme = behavior.orb_theme
        row.revision = value.revision
        row.updated_by_user_id = _uuid(value.updated_by_user_id)
        row.updated_at = value.updated_at

    @staticmethod
    def _profile_domain(row: VoiceProfileRecord) -> VoiceProfile:
        return VoiceProfile(
            public_id=row.public_id,
            organization_id=str(row.organization_id),
            name=row.name,
            enabled=row.enabled,
            behavior=VoiceProfileBehaviorV1(
                speech_language=row.speech_language,
                greeting_mode=row.greeting_mode,  # type: ignore[arg-type]
                greeting_text=row.greeting_text,
                interruption_enabled=row.interruption_enabled,
                vad_threshold=row.vad_threshold,
                vad_start_secs=row.vad_start_secs,
                vad_stop_secs=row.vad_stop_secs,
                turn_strategy=row.turn_strategy,  # type: ignore[arg-type]
                turn_stop_secs=row.turn_stop_secs,
                max_utterance_secs=row.max_utterance_secs,
                echo_cancellation=row.echo_cancellation,
                noise_suppression=row.noise_suppression,
                auto_gain_control=row.auto_gain_control,
                playback_gain=row.playback_gain,
                show_interim_transcript=row.show_interim_transcript,
                orb_theme=row.orb_theme,  # type: ignore[arg-type]
            ),
            transcription_assignment_revision=row.transcription_assignment_revision,
            response_assignment_revision=row.response_assignment_revision,
            synthesis_assignment_revision=row.synthesis_assignment_revision,
            revision=row.revision,
            created_by_user_id=str(row.created_by_user_id),
            updated_by_user_id=str(row.updated_by_user_id),
            created_at=row.created_at,  # type: ignore[arg-type]
            updated_at=row.updated_at,  # type: ignore[arg-type]
        )

    @staticmethod
    def _default_domain(
        row: OrganizationVoiceDefaultRecord,
        profile: VoiceProfileRecord,
    ) -> VoiceProfileDefault:
        return VoiceProfileDefault(
            organization_id=str(row.organization_id),
            profile_public_id=profile.public_id,
            profile_revision=row.profile_revision,
            revision=row.revision,
            updated_by_user_id=str(row.updated_by_user_id),
            updated_at=row.updated_at,  # type: ignore[arg-type]
        )

    @staticmethod
    def _verification_domain(
        row: VoiceProfileVerificationRecord,
        profile: VoiceProfileRecord,
    ) -> VoiceProfileVerification:
        snapshots = tuple(
            VoiceRoleSnapshot(
                organization_id=str(row.organization_id),
                role_id=role_id,  # type: ignore[arg-type]
                definition_revision=getattr(row, f"{prefix}_definition_revision"),
                assignment_revision=getattr(row, f"{prefix}_assignment_revision"),
                readiness_revision=getattr(row, f"{prefix}_readiness_revision"),
                catalog_composition_revision=row.catalog_composition_revision,
                adapter_revision=getattr(row, f"{prefix}_adapter_revision"),
                runtime_revision=getattr(row, f"{prefix}_runtime_revision"),
            )
            for prefix, role_id in (
                ("transcription", "voice.transcription"),
                ("response", "voice.response"),
                ("synthesis", "voice.synthesis"),
            )
        )
        return VoiceProfileVerification(
            public_id=row.public_id,
            organization_id=str(row.organization_id),
            profile_public_id=profile.public_id,
            profile_revision=row.profile_revision,
            role_snapshots=snapshots,  # type: ignore[arg-type]
            verification_kind="whole_profile",
            verification_version=row.verification_version,
            measurements=VoiceVerificationMeasurements(
                passed=row.passed,
                safe_reason=row.safe_reason,
                first_transcript_latency_ms=row.first_transcript_latency_ms,
                first_audio_latency_ms=row.first_audio_latency_ms,
                cancellation_latency_ms=row.cancellation_latency_ms,
                session_affinity_turns=row.session_affinity_turns,
            ),
            actor_user_id=str(row.actor_user_id),
            created_at=row.created_at,  # type: ignore[arg-type]
        )
