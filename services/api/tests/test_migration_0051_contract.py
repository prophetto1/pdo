from __future__ import annotations

from pathlib import Path

from sqlalchemy import inspect


MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "20260824_0051_local_runtime_client_receipts.py"
)


def test_migration_0051_is_forward_only_and_retains_binding_scoped_identities(
    postgres_db,
) -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    assert 'revision = "20260824_0051"' in source
    assert 'down_revision = "20260824_0050"' in source

    inspector = inspect(postgres_db)
    assert "local_runtime_client_receipts" in inspector.get_table_names()
    assert {
        column["name"]
        for column in inspector.get_columns("local_runtime_client_receipts")
    } == {"id", "binding_id", "message_id", "sequence", "received_at"}

    foreign_keys = inspector.get_foreign_keys("local_runtime_client_receipts")
    assert len(foreign_keys) == 1
    assert foreign_keys[0]["referred_table"] == "local_runtime_bindings"
    assert foreign_keys[0]["options"].get("ondelete") == "CASCADE"

    unique_columns = {
        tuple(constraint["column_names"])
        for constraint in inspector.get_unique_constraints(
            "local_runtime_client_receipts"
        )
    }
    assert ("binding_id", "message_id") in unique_columns
    assert ("binding_id", "sequence") in unique_columns


def test_migration_0051_backfills_the_latest_known_receipt_and_has_checks() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    for fragment in (
        "last_accepted_client_message_id",
        "last_accepted_client_sequence",
        "ck_local_runtime_client_receipts_sequence",
        "uq_local_runtime_client_receipts_binding_message",
        "uq_local_runtime_client_receipts_binding_sequence",
    ):
        assert fragment in source
    assert "ck_local_runtime_client_receipts_message_id" not in source
