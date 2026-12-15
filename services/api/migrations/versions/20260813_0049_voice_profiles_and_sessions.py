"""durable Voice Profiles, sessions, and digest-only offers

Revision ID: 20260813_0049
Revises: 20260813_0048
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "20260813_0049"
down_revision = "20260813_0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_chat_sessions_voice_scope",
        "chat_sessions",
        ["id", "session_hash", "organization_id", "project_id"],
    )
    op.create_unique_constraint(
        "uq_agent_runtime_sessions_voice_scope",
        "agent_runtime_sessions",
        ["id", "organization_id", "project_id", "chat_session_id"],
    )

    op.create_table(
        "voice_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=160), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "transcription_role_id",
            sa.String(length=120),
            nullable=False,
            server_default="voice.transcription",
        ),
        sa.Column("transcription_assignment_revision", sa.Integer(), nullable=False),
        sa.Column(
            "response_role_id",
            sa.String(length=120),
            nullable=False,
            server_default="voice.response",
        ),
        sa.Column("response_assignment_revision", sa.Integer(), nullable=False),
        sa.Column(
            "synthesis_role_id",
            sa.String(length=120),
            nullable=False,
            server_default="voice.synthesis",
        ),
        sa.Column("synthesis_assignment_revision", sa.Integer(), nullable=False),
        sa.Column("speech_language", sa.String(length=16), nullable=False),
        sa.Column("greeting_mode", sa.String(length=16), nullable=False),
        sa.Column("greeting_text", sa.String(length=500), nullable=True),
        sa.Column("interruption_enabled", sa.Boolean(), nullable=False),
        sa.Column("vad_threshold", sa.Float(), nullable=False),
        sa.Column("vad_start_secs", sa.Float(), nullable=False),
        sa.Column("vad_stop_secs", sa.Float(), nullable=False),
        sa.Column("turn_strategy", sa.String(length=32), nullable=False),
        sa.Column("turn_stop_secs", sa.Float(), nullable=False),
        sa.Column("max_utterance_secs", sa.Integer(), nullable=False),
        sa.Column("echo_cancellation", sa.Boolean(), nullable=False),
        sa.Column("noise_suppression", sa.Boolean(), nullable=False),
        sa.Column("auto_gain_control", sa.Boolean(), nullable=False),
        sa.Column("playback_gain", sa.Float(), nullable=False),
        sa.Column("show_interim_transcript", sa.Boolean(), nullable=False),
        sa.Column("orb_theme", sa.String(length=16), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "transcription_role_id = 'voice.transcription' "
            "AND response_role_id = 'voice.response' "
            "AND synthesis_role_id = 'voice.synthesis'",
            name="ck_voice_profiles_fixed_roles",
        ),
        sa.CheckConstraint(
            "transcription_assignment_revision > 0 "
            "AND response_assignment_revision > 0 "
            "AND synthesis_assignment_revision > 0 "
            "AND revision > 0",
            name="ck_voice_profiles_positive_revisions",
        ),
        sa.CheckConstraint("speech_language = 'en'", name="ck_voice_profiles_language"),
        sa.CheckConstraint(
            "(greeting_mode = 'none' AND greeting_text IS NULL) OR "
            "(greeting_mode = 'literal' AND length(greeting_text) BETWEEN 1 AND 500)",
            name="ck_voice_profiles_greeting",
        ),
        sa.CheckConstraint(
            "vad_threshold BETWEEN 0.1 AND 0.95 "
            "AND vad_start_secs BETWEEN 0.05 AND 2.0 "
            "AND vad_stop_secs BETWEEN 0.1 AND 5.0 "
            "AND turn_stop_secs BETWEEN 0.2 AND 8.0 "
            "AND max_utterance_secs BETWEEN 5 AND 180 "
            "AND playback_gain BETWEEN 0.0 AND 1.0",
            name="ck_voice_profiles_behavior_ranges",
        ),
        sa.CheckConstraint(
            "turn_strategy IN ('smart_turn_v3', 'vad_only')",
            name="ck_voice_profiles_turn_strategy",
        ),
        sa.CheckConstraint(
            "orb_theme IN ('bars', 'circle', 'cloud')",
            name="ck_voice_profiles_orb_theme",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "transcription_role_id"],
            [
                "organization_service_role_assignments.organization_id",
                "organization_service_role_assignments.role_id",
            ],
            name="fk_voice_profiles_transcription_assignment",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "response_role_id"],
            [
                "organization_service_role_assignments.organization_id",
                "organization_service_role_assignments.role_id",
            ],
            name="fk_voice_profiles_response_assignment",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "synthesis_role_id"],
            [
                "organization_service_role_assignments.organization_id",
                "organization_service_role_assignments.role_id",
            ],
            name="fk_voice_profiles_synthesis_assignment",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id", name="uq_voice_profiles_public_id"),
        sa.UniqueConstraint(
            "organization_id",
            "id",
            name="uq_voice_profiles_organization_id",
        ),
        sa.UniqueConstraint(
            "organization_id",
            "name",
            name="uq_voice_profiles_organization_name",
        ),
    )
    op.create_index(
        "ix_voice_profiles_organization_enabled_name",
        "voice_profiles",
        ["organization_id", "enabled", "name"],
    )

    op.create_table(
        "organization_voice_defaults",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("profile_revision", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "profile_revision > 0 AND revision > 0",
            name="ck_organization_voice_defaults_revisions",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "profile_id"],
            ["voice_profiles.organization_id", "voice_profiles.id"],
            name="fk_organization_voice_defaults_profile",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("organization_id"),
    )

    op.create_table(
        "voice_profile_verifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=160), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("profile_revision", sa.Integer(), nullable=False),
        sa.Column("transcription_definition_revision", sa.String(length=256), nullable=False),
        sa.Column("transcription_assignment_revision", sa.Integer(), nullable=False),
        sa.Column("transcription_readiness_revision", sa.String(length=256), nullable=False),
        sa.Column("transcription_adapter_revision", sa.String(length=256), nullable=False),
        sa.Column("transcription_runtime_revision", sa.String(length=256), nullable=False),
        sa.Column("response_definition_revision", sa.String(length=256), nullable=False),
        sa.Column("response_assignment_revision", sa.Integer(), nullable=False),
        sa.Column("response_readiness_revision", sa.String(length=256), nullable=False),
        sa.Column("response_adapter_revision", sa.String(length=256), nullable=False),
        sa.Column("response_runtime_revision", sa.String(length=256), nullable=False),
        sa.Column("synthesis_definition_revision", sa.String(length=256), nullable=False),
        sa.Column("synthesis_assignment_revision", sa.Integer(), nullable=False),
        sa.Column("synthesis_readiness_revision", sa.String(length=256), nullable=False),
        sa.Column("synthesis_adapter_revision", sa.String(length=256), nullable=False),
        sa.Column("synthesis_runtime_revision", sa.String(length=256), nullable=False),
        sa.Column("catalog_composition_revision", sa.String(length=256), nullable=False),
        sa.Column("verification_kind", sa.String(length=32), nullable=False),
        sa.Column("verification_version", sa.Integer(), nullable=False),
        sa.Column("first_transcript_latency_ms", sa.Integer(), nullable=False),
        sa.Column("first_audio_latency_ms", sa.Integer(), nullable=False),
        sa.Column("cancellation_latency_ms", sa.Integer(), nullable=False),
        sa.Column("session_affinity_turns", sa.Integer(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("safe_reason", sa.String(length=120), nullable=True),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "profile_revision > 0 "
            "AND transcription_assignment_revision > 0 "
            "AND response_assignment_revision > 0 "
            "AND synthesis_assignment_revision > 0 "
            "AND verification_version > 0",
            name="ck_voice_profile_verifications_revisions",
        ),
        sa.CheckConstraint(
            "verification_kind = 'whole_profile'",
            name="ck_voice_profile_verifications_kind",
        ),
        sa.CheckConstraint(
            "first_transcript_latency_ms BETWEEN 0 AND 120000 "
            "AND first_audio_latency_ms BETWEEN 0 AND 120000 "
            "AND cancellation_latency_ms BETWEEN 0 AND 30000 "
            "AND session_affinity_turns BETWEEN 0 AND 1000",
            name="ck_voice_profile_verifications_measurements",
        ),
        sa.CheckConstraint(
            "(passed AND safe_reason IS NULL) OR (NOT passed AND safe_reason LIKE 'voice.%')",
            name="ck_voice_profile_verifications_result",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "profile_id"],
            ["voice_profiles.organization_id", "voice_profiles.id"],
            name="fk_voice_profile_verifications_profile",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id", name="uq_voice_profile_verifications_public_id"),
    )
    op.create_index(
        "ix_voice_profile_verifications_profile_created",
        "voice_profile_verifications",
        ["organization_id", "profile_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "voice_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("public_id", sa.String(length=160), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("agent_public_id", sa.String(length=80), nullable=False),
        sa.Column("parent_chat_session_id", sa.Uuid(), nullable=False),
        sa.Column("room_session_hash", sa.String(length=80), nullable=False),
        sa.Column("runtime_session_id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("profile_revision", sa.Integer(), nullable=False),
        sa.Column("transcription_assignment_revision", sa.Integer(), nullable=False),
        sa.Column("response_assignment_revision", sa.Integer(), nullable=False),
        sa.Column("synthesis_assignment_revision", sa.Integer(), nullable=False),
        sa.Column("transcription_readiness_revision", sa.String(length=256), nullable=False),
        sa.Column("response_readiness_revision", sa.String(length=256), nullable=False),
        sa.Column("synthesis_readiness_revision", sa.String(length=256), nullable=False),
        sa.Column("catalog_composition_revision", sa.String(length=256), nullable=False),
        sa.Column("runtime_revision", sa.String(length=256), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column(
            "reconnect_episode_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("last_acknowledged_room_cursor", sa.String(length=160), nullable=True),
        sa.Column("reconnect_deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("safe_terminal_reason", sa.String(length=120), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("connecting_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("active_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconnecting_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "profile_revision > 0 "
            "AND transcription_assignment_revision > 0 "
            "AND response_assignment_revision > 0 "
            "AND synthesis_assignment_revision > 0 "
            "AND revision > 0",
            name="ck_voice_sessions_positive_revisions",
        ),
        sa.CheckConstraint(
            "state IN ('awaiting_offer', 'connecting', 'active', 'reconnecting', 'stopped', 'failed')",
            name="ck_voice_sessions_state",
        ),
        sa.CheckConstraint(
            "reconnect_episode_count BETWEEN 0 AND 1",
            name="ck_voice_sessions_reconnect_count",
        ),
        sa.CheckConstraint(
            "last_acknowledged_room_cursor IS NULL OR "
            "length(last_acknowledged_room_cursor) BETWEEN 1 AND 160",
            name="ck_voice_sessions_room_cursor",
        ),
        sa.CheckConstraint(
            "safe_terminal_reason IS NULL OR safe_terminal_reason LIKE 'voice.%'",
            name="ck_voice_sessions_safe_terminal_reason",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id"],
            ["projects.organization_id", "projects.id"],
            name="fk_voice_sessions_project",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "project_id", "agent_public_id"],
            [
                "agent_definitions.organization_id",
                "agent_definitions.project_id",
                "agent_definitions.public_id",
            ],
            name="fk_voice_sessions_agent",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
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
        sa.ForeignKeyConstraint(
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
        sa.ForeignKeyConstraint(
            ["organization_id", "profile_id"],
            ["voice_profiles.organization_id", "voice_profiles.id"],
            name="fk_voice_sessions_profile",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("public_id", name="uq_voice_sessions_public_id"),
    )
    op.create_index(
        "uq_voice_sessions_active_runtime",
        "voice_sessions",
        ["runtime_session_id"],
        unique=True,
        postgresql_where=sa.text(
            "state IN ('awaiting_offer', 'connecting', 'active', 'reconnecting')"
        ),
    )
    op.create_index(
        "ix_voice_sessions_org_project_session",
        "voice_sessions",
        ["organization_id", "project_id", "parent_chat_session_id", "created_at"],
    )
    op.create_index(
        "ix_voice_sessions_terminal_time",
        "voice_sessions",
        ["organization_id", sa.text("COALESCE(stopped_at, failed_at) DESC")],
        postgresql_where=sa.text("state IN ('stopped', 'failed')"),
    )

    op.create_table(
        "voice_session_offers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("voice_session_id", sa.Uuid(), nullable=False),
        sa.Column("voice_session_revision", sa.Integer(), nullable=False),
        sa.Column("token_digest", sa.LargeBinary(length=32), nullable=False),
        sa.Column("authenticated_user_id", sa.Uuid(), nullable=False),
        sa.Column("session_hash", sa.String(length=80), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "voice_session_revision > 0",
            name="ck_voice_session_offers_revision",
        ),
        sa.CheckConstraint(
            "octet_length(token_digest) = 32",
            name="ck_voice_session_offers_digest",
        ),
        sa.CheckConstraint(
            "expires_at > created_at",
            name="ck_voice_session_offers_expiry",
        ),
        sa.CheckConstraint(
            "consumed_at IS NULL OR replaced_at IS NULL",
            name="ck_voice_session_offers_terminal",
        ),
        sa.ForeignKeyConstraint(
            ["voice_session_id"],
            ["voice_sessions.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["authenticated_user_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["session_hash"],
            ["chat_sessions.session_hash"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_voice_session_offers_live_revision",
        "voice_session_offers",
        ["voice_session_id", "voice_session_revision"],
        unique=True,
        postgresql_where=sa.text("consumed_at IS NULL AND replaced_at IS NULL"),
    )
    op.create_index(
        "ix_voice_session_offers_expiry",
        "voice_session_offers",
        ["expires_at"],
        postgresql_where=sa.text("consumed_at IS NULL AND replaced_at IS NULL"),
    )

    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            CREATE FUNCTION pdo_reject_voice_verification_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'voice profile verification evidence is append-only'
                    USING ERRCODE = '55000';
            END;
            $$
            """
        )
    )
    bind.execute(
        sa.text(
            """
            CREATE TRIGGER trg_voice_profile_verifications_append_only
            BEFORE UPDATE OR DELETE ON voice_profile_verifications
            FOR EACH ROW
            EXECUTE FUNCTION pdo_reject_voice_verification_mutation()
            """
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    protected_counts = {
        table: bind.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one()
        for table in (
            "voice_profiles",
            "organization_voice_defaults",
            "voice_profile_verifications",
            "voice_sessions",
            "voice_session_offers",
        )
    }
    if any(protected_counts.values()):
        raise RuntimeError(
            "voice profile/session downgrade refused because durable custody would be discarded"
        )

    bind.execute(
        sa.text(
            "DROP TRIGGER trg_voice_profile_verifications_append_only "
            "ON voice_profile_verifications"
        )
    )
    bind.execute(sa.text("DROP FUNCTION pdo_reject_voice_verification_mutation()"))
    op.drop_index("ix_voice_session_offers_expiry", table_name="voice_session_offers")
    op.drop_index(
        "uq_voice_session_offers_live_revision",
        table_name="voice_session_offers",
    )
    op.drop_table("voice_session_offers")
    op.drop_index("ix_voice_sessions_terminal_time", table_name="voice_sessions")
    op.drop_index("ix_voice_sessions_org_project_session", table_name="voice_sessions")
    op.drop_index("uq_voice_sessions_active_runtime", table_name="voice_sessions")
    op.drop_table("voice_sessions")
    op.drop_index(
        "ix_voice_profile_verifications_profile_created",
        table_name="voice_profile_verifications",
    )
    op.drop_table("voice_profile_verifications")
    op.drop_table("organization_voice_defaults")
    op.drop_index(
        "ix_voice_profiles_organization_enabled_name",
        table_name="voice_profiles",
    )
    op.drop_table("voice_profiles")
    op.drop_constraint(
        "uq_agent_runtime_sessions_voice_scope",
        "agent_runtime_sessions",
        type_="unique",
    )
    op.drop_constraint(
        "uq_chat_sessions_voice_scope",
        "chat_sessions",
        type_="unique",
    )
