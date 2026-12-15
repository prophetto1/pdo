from __future__ import annotations

import importlib

import pytest


def _required_module(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        pytest.fail(f"Repository Inspector path behavior module is missing: {name} ({exc})")


def test_generated_path_classifier_is_narrow_and_config_remains_relevant() -> None:
    module = _required_module("app.repository_inspector_paths")
    assert module.INSPECTOR_CONFIG_PATH == ".pdo/config/repository-inspector.json"
    assert module.INSPECTOR_GENERATED_ROOT == ".pdo/tests/repository-inspector"
    assert module.INSPECTOR_RUNS_ROOT == ".pdo/tests/repository-inspector/runs"
    generated = module.is_repository_inspector_generated_path
    assert generated(".pdo/tests/repository-inspector/index.json") is True
    assert generated(".pdo/tests/repository-inspector/runs/rir_" + "0" * 32 + "/run.json") is True
    assert generated(".pdo/config/repository-inspector.json") is False
    assert generated(".pdo/tests/another-tool/result.json") is False
    assert generated("apps/web/src/App.tsx") is False


@pytest.mark.parametrize(
    "unsafe",
    ["../escape.ts", "/absolute.ts", "C:/escape.ts", "//server/share.ts", ".git/config"],
)
def test_shared_repository_path_authority_rejects_escape_and_git(unsafe: str, tmp_path) -> None:
    module = _required_module("app.repository_paths")
    resolve = getattr(module, "resolve_repository_relative_path", None)
    assert callable(resolve), "shared repository path authority is not implemented"
    with pytest.raises(ValueError):
        resolve(tmp_path, unsafe, deny_git=True, deny_prefixes=())
