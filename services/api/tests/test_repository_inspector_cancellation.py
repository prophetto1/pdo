from __future__ import annotations

import importlib

import pytest


def _process_module():
    try:
        return importlib.import_module("app.repository_inspector_process")
    except ModuleNotFoundError as exc:
        pytest.fail(f"Repository Inspector process module is missing ({exc})")


def test_analyzer_environment_drops_credentials_proxy_and_node_injection() -> None:
    module = _process_module()
    build_environment = getattr(module, "build_analyzer_environment", None)
    assert callable(build_environment), "build_analyzer_environment is not implemented"
    environment = build_environment(
        {
            "PATH": "safe-path",
            "TEMP": "safe-temp",
            "LANG": "en_US.UTF-8",
            "NODE_OPTIONS": "--require attacker.js",
            "NODE_PATH": "attacker-modules",
            "HTTPS_PROXY": "https://proxy.invalid",
            "PDO_DATABASE_URL": "secret",
            "OPENAI_API_KEY": "secret",
            "SESSION_TOKEN": "secret",
        }
    )
    assert environment.get("PATH") == "safe-path"
    assert environment.get("TEMP") == "safe-temp"
    assert environment.get("LANG") == "en_US.UTF-8"
    for forbidden in (
        "NODE_OPTIONS",
        "NODE_PATH",
        "HTTPS_PROXY",
        "PDO_DATABASE_URL",
        "OPENAI_API_KEY",
        "SESSION_TOKEN",
    ):
        assert forbidden not in environment


def test_process_controller_exposes_bounded_cancel_and_shutdown() -> None:
    module = _process_module()
    controller = getattr(module, "RepositoryInspectorProcessController", None)
    assert controller is not None, "RepositoryInspectorProcessController is not implemented"
    assert callable(getattr(controller, "run", None))
    assert callable(getattr(controller, "cancel", None))
    assert callable(getattr(controller, "shutdown", None))
