from __future__ import annotations

import importlib

import pytest


def _source_module():
    try:
        return importlib.import_module("app.repository_inspector_source")
    except ModuleNotFoundError as exc:
        pytest.fail(f"Repository Inspector freshness module is missing ({exc})")


def test_input_fingerprint_is_stable_and_content_bound() -> None:
    module = _source_module()
    compute = getattr(module, "compute_input_fingerprint", None)
    assert callable(compute), "compute_input_fingerprint is not implemented"
    inputs = {
        "schema_version": "pdo.repository-inspector.input-fingerprint.v1",
        "inspector_id": "icons",
        "inspector_version": "1",
        "source_manifest_sha256": "1" * 64,
        "configuration_sha256": "2" * 64,
        "analyzer_contract_sha256": "3" * 64,
        "rule_set_sha256": "4" * 64,
    }
    first = compute(**inputs)
    assert first == compute(**dict(reversed(tuple(inputs.items()))))
    assert len(first) == 64
    for key in (
        "source_manifest_sha256",
        "configuration_sha256",
        "analyzer_contract_sha256",
        "rule_set_sha256",
    ):
        changed = dict(inputs)
        changed[key] = "f" * 64
        assert compute(**changed) != first, key


def test_watcher_generation_and_git_dirty_are_not_fingerprint_inputs() -> None:
    module = _source_module()
    compute = getattr(module, "compute_input_fingerprint", None)
    assert callable(compute)
    with pytest.raises(TypeError):
        compute(
            schema_version="pdo.repository-inspector.input-fingerprint.v1",
            inspector_id="icons",
            inspector_version="1",
            source_manifest_sha256="1" * 64,
            configuration_sha256="2" * 64,
            analyzer_contract_sha256="3" * 64,
            rule_set_sha256="4" * 64,
            watcher_generation=7,
            git_dirty=True,
        )
