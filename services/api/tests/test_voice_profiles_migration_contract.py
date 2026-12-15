from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import inspect, text

from app.stores.voice_profiles_db import (
    OrganizationVoiceDefaultRecord,
    VoiceProfileRecord,
    VoiceProfileVerificationRecord,
)
from app.stores.voice_sessions_db import VoiceSessionOfferRecord, VoiceSessionRecord


def test_voice_profile_tables_are_scalar_closed_and_offer_is_digest_only() -> None:
    profile_columns = set(VoiceProfileRecord.__table__.columns.keys())
    assert {
        "transcription_role_id",
        "response_role_id",
        "synthesis_role_id",
        "speech_language",
        "turn_strategy",
        "orb_theme",
        "revision",
    }.issubset(profile_columns)
    assert not profile_columns.intersection(
        {
            "provider",
            "connection",
            "service",
            "model",
            "variant",
            "voice",
            "credential",
            "executable",
            "endpoint",
            "path",
            "command",
            "settings_json",
            "behavior_json",
        }
    )

    evidence_columns = set(VoiceProfileVerificationRecord.__table__.columns.keys())
    assert not evidence_columns.intersection(
        {"prompt", "transcript", "response", "audio", "provider_body", "secret", "metrics_json"}
    )
    offer_columns = set(VoiceSessionOfferRecord.__table__.columns.keys())
    assert "token_digest" in offer_columns
    assert not offer_columns.intersection(
        {"token", "offer_token", "plaintext_token", "sdp", "ice", "audio"}
    )
    session_columns = set(VoiceSessionRecord.__table__.columns.keys())
    assert {
        "reconnect_episode_count",
        "last_acknowledged_room_cursor",
        "reconnect_deadline_at",
        "reconnecting_at",
    }.issubset(session_columns)
    assert not session_columns.intersection(
        {"transcript", "audio", "provider", "model", "credential", "sdp", "ice"}
    )


def test_voice_migration_is_single_head_additive_and_custody_guarded() -> None:
    source = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "20260813_0049_voice_profiles_and_sessions.py"
    ).read_text(encoding="utf-8")
    assert 'revision = "20260813_0049"' in source
    assert 'down_revision = "20260813_0048"' in source
    for table in (
        "voice_profiles",
        "organization_voice_defaults",
        "voice_profile_verifications",
        "voice_sessions",
        "voice_session_offers",
    ):
        assert f'"{table}"' in source
    assert "pdo_reject_voice_verification_mutation" in source
    assert "octet_length(token_digest) = 32" in source
    assert "uq_voice_sessions_active_runtime" in source
    assert "ck_voice_sessions_reconnect_count" in source
    assert "ck_voice_sessions_room_cursor" in source
    assert "downgrade refused because durable custody would be discarded" in source
    assert "UPDATE model_providers" not in source
    assert "UPDATE platform_voice_configs" not in source
    assert "api_key_env" not in source


@pytest.fixture
def voice_migration_database():
    from tests.migration_case_database import fresh_migration_database
    with fresh_migration_database("voice_profiles") as fixture:
        yield fixture


def test_voice_migration_rehearses_upgrade_downgrade_reupgrade_without_legacy_rewrite(
    voice_migration_database,
) -> None:
    from app.stores.identity_db import SqlAlchemyIdentityStore

    postgres_db = voice_migration_database.engine
    migrate = voice_migration_database.migrate
    migrate("downgrade", "20260813_0048")
    identity = SqlAlchemyIdentityStore(postgres_db)
    owner = identity.create_user(
        email="voice-migration-owner@example.test",
        display_name="Voice Migration Owner",
    )
    organization = identity.create_organization(
        name="Voice Migration Organization",
        created_by_user_id=owner["id"],
    )
    identity.add_membership(
        organization_id=organization["id"],
        user_id=owner["id"],
        role="owner",
    )
    with postgres_db.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO platform_voice_configs
                    (config_key, schema_version, config_json, revision_id,
                     created_at, updated_at, updated_by_user_id)
                VALUES
                    ('voice-migration-contract', 'pdo.platform-voice.v1',
                     CAST(:config AS jsonb), CAST(:revision AS uuid),
                     now(), now(), CAST(:owner AS uuid))
                """
            ),
            {
                "config": json.dumps({"mode": "off", "marker": "preserve-me"}),
                "revision": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                "owner": owner["id"],
            },
        )
        connection.execute(
            text(
                """
                INSERT INTO model_providers
                    (uid, name, provider, model, base_url, api_key_env, enabled,
                     created_at, updated_at, created_by, updated_by,
                     public_id, organization_id, label, provider_id,
                     connection_kind, auth_method_id, endpoint_profile_id,
                     runtime_profile_id, status, last_error_code,
                     credential_expires_at, version,
                     created_by_user_id, updated_by_user_id)
                VALUES
                    ('bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
                     'Voice Migration Provider', 'OpenAI', 'gpt-5.4', '', '', false,
                     1.0, 1.0, 'migration', 'migration',
                     'pc_voice_migration', CAST(:organization AS uuid),
                     'Voice Migration Provider', 'openai', 'api', 'openai.api-key',
                     'openai.public-api', NULL, 'disconnected', NULL, NULL, 1,
                     CAST(:owner AS uuid), CAST(:owner AS uuid))
                """
            ),
            {"organization": organization["id"], "owner": owner["id"]},
        )
        before_provider = (
            connection.execute(
                text(
                    "SELECT public_id, organization_id, label, provider_id, status, version "
                    "FROM model_providers WHERE public_id = 'pc_voice_migration'"
                )
            )
            .mappings()
            .one()
        )
        before_config = (
            connection.execute(
                text(
                    "SELECT schema_version, config_json, revision_id, updated_by_user_id "
                    "FROM platform_voice_configs WHERE config_key = 'voice-migration-contract'"
                )
            )
            .mappings()
            .one()
        )

    try:
        migrate("upgrade", "20260813_0049")
        tables = set(inspect(postgres_db).get_table_names())
        assert {
            VoiceProfileRecord.__tablename__,
            OrganizationVoiceDefaultRecord.__tablename__,
            VoiceProfileVerificationRecord.__tablename__,
            VoiceSessionRecord.__tablename__,
            VoiceSessionOfferRecord.__tablename__,
        }.issubset(tables)

        migrate("downgrade", "20260813_0048")
        downgraded_tables = set(inspect(postgres_db).get_table_names())
        assert "voice_profiles" not in downgraded_tables
        with postgres_db.connect() as connection:
            after_provider = (
                connection.execute(
                    text(
                        "SELECT public_id, organization_id, label, provider_id, status, version "
                        "FROM model_providers WHERE public_id = 'pc_voice_migration'"
                    )
                )
                .mappings()
                .one()
            )
            after_config = (
                connection.execute(
                    text(
                        "SELECT schema_version, config_json, revision_id, updated_by_user_id "
                        "FROM platform_voice_configs WHERE config_key = 'voice-migration-contract'"
                    )
                )
                .mappings()
                .one()
            )
        assert dict(after_provider) == dict(before_provider)
        assert dict(after_config) == dict(before_config)

        migrate("upgrade", "20260813_0049")
        assert "voice_sessions" in set(inspect(postgres_db).get_table_names())
    finally:
        migrate("upgrade", "head")
