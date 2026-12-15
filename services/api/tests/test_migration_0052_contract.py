from __future__ import annotations

import importlib.util
from pathlib import Path


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "migrations"
    / "versions"
    / "20260824_0052_unique_project_repository_owner.py"
)
_SPEC = importlib.util.spec_from_file_location("migration_0052", _MIGRATION_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MIGRATION)


def test_migration_0052_extends_current_head_and_names_the_model_constraint():
    assert _MIGRATION.revision == "20260824_0052"
    assert _MIGRATION.down_revision == "20260824_0051"
    assert (
        _MIGRATION.CONSTRAINT_NAME
        == "uq_project_repository_bindings_organization_repository"
    )


def test_migration_0052_audits_duplicate_ownership_before_constraint(monkeypatch):
    events: list[tuple[str, object]] = []

    class _Result:
        def scalar_one(self):
            return 1

    class _Connection:
        def execute(self, statement):
            events.append(("execute", statement))
            return _Result()

    monkeypatch.setattr(_MIGRATION.op, "get_bind", lambda: _Connection())
    monkeypatch.setattr(
        _MIGRATION.op,
        "create_unique_constraint",
        lambda *args, **kwargs: events.append(("constraint", (args, kwargs))),
    )

    try:
        _MIGRATION.upgrade()
    except RuntimeError as exc:
        assert "repositories are bound to multiple projects" in str(exc)
    else:
        raise AssertionError("duplicate ownership must block the migration")
    assert [event[0] for event in events] == ["execute"]
