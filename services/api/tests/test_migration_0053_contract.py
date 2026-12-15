from __future__ import annotations

import importlib.util
from pathlib import Path


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "20260825_0053_project_folder_lifecycle_claims.py"
)
_SPEC = importlib.util.spec_from_file_location("migration_0053", _MIGRATION_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MIGRATION)


def test_migration_0053_extends_current_head_and_reserves_only_live_claims():
    assert _MIGRATION.revision == "20260825_0053"
    assert _MIGRATION.down_revision == "20260824_0052"
    assert _MIGRATION.LIVE_STATES_SQL == (
        "state IN ('pending', 'executing', 'failed_recoverable')"
    )
