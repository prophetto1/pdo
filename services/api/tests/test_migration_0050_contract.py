from __future__ import annotations

from pathlib import Path

from sqlalchemy import inspect


MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "20260824_0050_local_runtime_bindings.py"
)


def test_migration_0050_is_linear_and_contains_the_locked_authorities(postgres_db) -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    assert 'revision = "20260824_0050"' in source
    assert 'down_revision = "20260813_0049"' in source

    inspector = inspect(postgres_db)
    assert {
        "local_runtime_enrollments",
        "local_runtime_bindings",
        "local_runtime_server_frames",
    }.issubset(inspector.get_table_names())

    enrollment_columns = {
        column["name"] for column in inspector.get_columns("local_runtime_enrollments")
    }
    assert enrollment_columns == {
        "id",
        "public_id",
        "organization_id",
        "project_id",
        "created_by_user_id",
        "secret_hash",
        "expires_at",
        "consumed_at",
        "created_at",
        "updated_at",
    }

    binding_columns = {
        column["name"] for column in inspector.get_columns("local_runtime_bindings")
    }
    assert {
        "public_id",
        "organization_id",
        "project_id",
        "credential_hash",
        "capabilities",
        "last_accepted_client_sequence",
        "next_server_sequence",
        "last_acknowledged_server_sequence",
        "revoked_at",
    }.issubset(binding_columns)

    frame_columns = {
        column["name"] for column in inspector.get_columns("local_runtime_server_frames")
    }
    assert frame_columns == {
        "id",
        "binding_id",
        "message_id",
        "sequence",
        "frame_kind",
        "serialized_frame",
        "created_at",
        "acknowledged_at",
    }

    binding_foreign_keys = inspector.get_foreign_keys("local_runtime_bindings")
    assert {foreign_key["referred_table"] for foreign_key in binding_foreign_keys} >= {
        "organizations",
        "projects",
        "users",
    }


def test_migration_0050_has_secret_sequence_scope_and_revocation_checks() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    for fragment in (
        "ck_local_runtime_enrollments_secret_hash",
        "ck_local_runtime_bindings_credential_hash",
        "ck_local_runtime_bindings_protocol_version",
        "ck_local_runtime_bindings_status",
        "ck_local_runtime_bindings_sequences",
        "ck_local_runtime_bindings_revocation",
        "uq_local_runtime_bindings_scope_installation",
        "uq_local_runtime_server_frames_binding_message",
        "uq_local_runtime_server_frames_binding_sequence",
        "ck_local_runtime_server_frames_size",
    ):
        assert fragment in source
