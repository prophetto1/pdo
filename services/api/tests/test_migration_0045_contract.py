from __future__ import annotations

import importlib.util
from pathlib import Path


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "20260811_0045_project_dock_locations.py"
)
_SPEC = importlib.util.spec_from_file_location("pdo_migration_0045", _MIGRATION_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MIGRATION)
_SOURCE = _MIGRATION_PATH.read_text(encoding="utf-8")


def test_migration_0045_extends_the_single_head() -> None:
    assert _MIGRATION.revision == "20260811_0045"
    assert _MIGRATION.down_revision == "20260809_0044"


def test_migration_0045_has_project_host_feature_uniqueness_and_shape_checks() -> None:
    assert "uq_project_dock_locations_scope" in _SOURCE
    assert "organization_id" in _SOURCE
    assert "project_id" in _SOURCE
    assert "host_key" in _SOURCE
    assert "feature" in _SOURCE
    assert "ck_project_dock_locations_shape" in _SOURCE
    assert "project_relative_path" in _SOURCE
    assert "canonical_root" in _SOURCE


def test_migration_0045_downgrade_only_removes_image_location_authority() -> None:
    downgrade_source = _SOURCE.split("def downgrade()", 1)[1]
    assert 'op.drop_table("project_dock_locations")' in downgrade_source
    assert "drop_column" not in downgrade_source
    assert "platform_repositories" not in downgrade_source
