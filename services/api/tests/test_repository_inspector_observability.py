from __future__ import annotations

import importlib

import pytest


def _observability_module():
    try:
        return importlib.import_module("app.repository_inspector_observability")
    except ModuleNotFoundError as exc:
        pytest.fail(f"Repository Inspector observability module is missing ({exc})")


def test_observability_names_are_exact_and_attributes_are_allowlisted() -> None:
    module = _observability_module()
    assert tuple(module.SPAN_NAMES) == (
        "pdo.repository_inspector.run",
        "pdo.repository_inspector.enumerate",
        "pdo.repository_inspector.analyze",
        "pdo.repository_inspector.persist",
        "pdo.repository_inspector.cancel",
    )
    assert tuple(module.COUNTER_NAMES) == (
        "pdo.repository_inspector.runs.created",
        "pdo.repository_inspector.runs.completed",
        "pdo.repository_inspector.runs.failed",
        "pdo.repository_inspector.runs.cancelled",
        "pdo.repository_inspector.runs.integrity_failed",
    )
    filter_attributes = getattr(module, "filter_observability_attributes", None)
    assert callable(filter_attributes)
    filtered = filter_attributes(
        {
            "inspector": "icons",
            "mode": "inspect",
            "status": "running",
            "source.files": 4,
            "absolute_path": "E:/sensitive/repository",
            "source_context": "secret source",
            "stderr": "secret stderr",
            "token": "secret token",
        }
    )
    assert filtered["inspector"] == "icons"
    assert filtered["mode"] == "inspect"
    assert filtered["status"] == "running"
    assert filtered["source.files"] == 4
    assert not {"absolute_path", "source_context", "stderr", "token"} & filtered.keys()
