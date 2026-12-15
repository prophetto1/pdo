from __future__ import annotations

import importlib.util
from pathlib import Path


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "20260811_0047_agent_creation_profile.py"
)
_SPEC = importlib.util.spec_from_file_location(
    "pdo_migration_0047",
    _MIGRATION_PATH,
)
assert _SPEC is not None and _SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MIGRATION)
_SOURCE = _MIGRATION_PATH.read_text(encoding="utf-8")


def test_migration_0047_extends_the_single_head() -> None:
    assert _MIGRATION.revision == "20260811_0047"
    assert _MIGRATION.down_revision == "20260811_0046"


def test_migration_0047_backfills_legacy_profile_without_guessing() -> None:
    assert 'connection_id = \'legacy\'' in _SOURCE
    assert 'connection_kind = \'legacy\'' in _SOURCE
    assert 'harness_id = \'legacy\'' in _SOURCE
    assert "ck_agent_definitions_connection_kind" in _SOURCE


def test_migration_0047_downgrade_only_removes_creation_profile_columns() -> None:
    downgrade_source = _SOURCE.split("def downgrade()", 1)[1]
    assert 'op.drop_column("agent_definitions", "harness_id")' in downgrade_source
    assert 'op.drop_column("agent_definitions", "connection_kind")' in downgrade_source
    assert 'op.drop_column("agent_definitions", "connection_id")' in downgrade_source
    assert "drop_table" not in downgrade_source
