from __future__ import annotations

import importlib.util
from pathlib import Path


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "20260809_0043_repair_user_account_kind_lineage.py"
)
_SPEC = importlib.util.spec_from_file_location("pdo_migration_0043", _MIGRATION_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MIGRATION)


def test_migration_0043_is_the_forward_only_lineage_repair() -> None:
    assert _MIGRATION.revision == "20260809_0043"
    assert _MIGRATION.down_revision == "20260808_0042"


def test_migration_0043_accepts_equivalent_postgres_account_kind_checks() -> None:
    original_rendering = _MIGRATION._Constraint(
        "c",
        "CHECK (account_kind::text = ANY (ARRAY["
        "'human'::character varying, 'test'::character varying]::text[]))",
    )
    restored_rendering = _MIGRATION._Constraint(
        "c",
        "CHECK (account_kind::text = ANY (ARRAY["
        "'human'::character varying::text, 'test'::character varying::text]))",
    )

    assert _MIGRATION._is_account_kind_check(original_rendering)
    assert _MIGRATION._is_account_kind_check(restored_rendering)


def test_migration_0043_requires_the_exact_test_id_invariant_and_uniqueness() -> None:
    expected_check = _MIGRATION._Constraint(
        "c",
        "CHECK (account_kind::text = 'test'::text AND "
        "test_id_public_id IS NOT NULL OR account_kind::text = 'human'::text "
        "AND test_id_public_id IS NULL)",
    )
    weakened_check = _MIGRATION._Constraint(
        "c",
        "CHECK (account_kind::text = 'test'::text OR test_id_public_id IS NULL)",
    )
    expected_unique = _MIGRATION._Constraint("u", "UNIQUE (test_id_public_id)")

    assert _MIGRATION._is_test_id_check(expected_check)
    assert not _MIGRATION._is_test_id_check(weakened_check)
    assert _MIGRATION._is_test_id_unique(expected_unique)
