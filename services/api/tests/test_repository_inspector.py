from __future__ import annotations

import importlib
from pathlib import Path

import pytest


def _required_module(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        pytest.fail(f"Repository Inspector behavior module is missing: {name} ({exc})")


def test_run_vocabulary_and_hard_ceilings_are_exact() -> None:
    module = _required_module("app.repository_inspector")
    assert tuple(module.RUN_STATUSES) == (
        "queued",
        "running",
        "cancel_requested",
        "succeeded",
        "failed",
        "cancelled",
        "interrupted",
    )
    assert tuple(module.RUN_PHASES) == (
        "queued",
        "custody_preflight",
        "enumerating",
        "analyzing",
        "validating",
        "persisting",
        "terminal",
    )
    assert tuple(module.RUN_OUTCOMES) == (
        "passed",
        "failed",
        "partial",
        "not_evaluated",
    )
    assert tuple(module.FRESHNESS_STATES) == (
        "pending",
        "current",
        "stale",
        "unavailable",
    )
    assert module.HARD_CEILINGS == {
        "config_bytes": 256 * 1024,
        "source_files": 25_000,
        "source_file_bytes": 5 * 1024 * 1024,
        "source_total_bytes": 512 * 1024 * 1024,
        "occurrences": 100_000,
        "stdout_bytes": 32 * 1024 * 1024,
        "stderr_bytes": 256 * 1024,
        "summary_bytes": 1024 * 1024,
        "context_scalars": 240,
        "wall_time_seconds": 180,
    }


def test_service_is_explicit_and_has_no_platform_database_run_table() -> None:
    module = _required_module("app.repository_inspector")
    service_type = getattr(module, "RepositoryInspectorService", None)
    assert service_type is not None, "RepositoryInspectorService is not implemented"
    assert callable(getattr(service_type, "start_run", None))
    assert callable(getattr(service_type, "cancel_run", None))
    assert callable(getattr(service_type, "recover", None))
    assert not any(
        "repository_inspector" in path.name
        for path in (Path(__file__).parents[1] / "migrations" / "versions").glob("*.py")
    ), "Repository Inspector must not add a platform database migration"
