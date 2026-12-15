"""PDO Director home-resolution and containment contracts."""

from __future__ import annotations

import ast
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import patch

from app.director import pdo_constants
from app.director.agent import file_safety

DIRECTOR = Path(__file__).resolve().parents[1] / "app" / "director"


def _assert_beneath(root: Path, candidate: Path) -> None:
    candidate.resolve().relative_to(root.resolve())


def _function_source(relative: str, function_name: str, class_name: str | None = None) -> str:
    source = (DIRECTOR / relative).read_text(encoding="utf-8")
    tree = ast.parse(source)
    owner: ast.AST = tree
    if class_name is not None:
        owner = next(
            node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name
        )
    function = next(
        node
        for node in getattr(owner, "body")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function_name
    )
    return ast.get_source_segment(source, function) or ""


def _isolated_functions(relative: str, *function_names: str) -> dict[str, object]:
    """Load selected functions without importing the incomplete Director runtime."""
    source = (DIRECTOR / relative).read_text(encoding="utf-8")
    tree = ast.parse(source)
    selected = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in function_names
    ]
    assert {node.name for node in selected} == set(function_names)
    module = ast.Module(
        body=[
            ast.ImportFrom(
                module="__future__",
                names=[ast.alias(name="annotations")],
                level=0,
            ),
            *selected,
        ],
        type_ignores=[],
    )
    namespace: dict[str, object] = {
        "Any": Any,
        "Dict": Dict,
        "Path": Path,
        "os": os,
        "sys": sys,
    }
    exec(compile(ast.fix_missing_locations(module), relative, "exec"), namespace)
    return namespace


def test_windows_default_is_local_appdata_pdo_and_ignores_hermes_home() -> None:
    with tempfile.TemporaryDirectory() as directory:
        local_appdata = Path(directory) / "Local"
        forbidden = Path(directory) / "hermes"
        environment = {"LOCALAPPDATA": str(local_appdata), "HERMES_HOME": str(forbidden)}
        with patch.dict(os.environ, environment, clear=True), patch.object(
            pdo_constants.sys, "platform", "win32"
        ):
            assert pdo_constants.get_process_pdo_home() == local_appdata / "pdo"
            assert pdo_constants.get_pdo_home() == local_appdata / "pdo"
            assert pdo_constants.get_platform_default_pdo_home() == local_appdata / "pdo"
            assert pdo_constants.get_process_pdo_home() != forbidden


def test_live_home_consumers_do_not_substitute_posix_default_on_windows() -> None:
    consumers = (
        ("agent/estop.py", "_pdo_home", None, "get_pdo_home"),
        ("agent/nous_rate_guard.py", "_state_path", None, "get_pdo_home"),
        ("tools/file_tools.py", "_get_real_pdo_home", None, "get_pdo_home"),
        ("tools/mcp_tool.py", "_resolve_stdio_command", None, "get_pdo_home"),
        ("agent/transports/codex_app_server.py", "__init__", "CodexAppServerClient", "get_pdo_home"),
        (
            "agent/credential_pool.py",
            "_write_through_provider_state_to_global_root",
            None,
            "get_platform_default_pdo_home",
        ),
    )
    for relative, function_name, class_name, canonical_resolver in consumers:
        source = _function_source(relative, function_name, class_name)
        assert "~/.pdo" not in source, relative
        assert canonical_resolver in source, relative


def test_pytest_write_through_guard_uses_unpatched_native_windows_auth_path() -> None:
    namespace = _isolated_functions(
        "agent/credential_pool.py",
        "_write_through_provider_state_to_global_root",
    )
    persisted: list[Path] = []

    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        local_appdata = base / "Local"
        real_auth = local_appdata / "pdo" / "auth.json"
        namespace["sys"] = SimpleNamespace(platform="win32")
        namespace["auth_mod"] = SimpleNamespace(
            _global_auth_file_path=lambda: real_auth,
            _persist_provider_state_to_store=(
                lambda _provider, _state, path, **_kwargs: persisted.append(path)
            ),
        )
        namespace["logger"] = SimpleNamespace(debug=lambda *_args, **_kwargs: None)
        namespace["get_platform_default_pdo_home"] = (
            pdo_constants.get_platform_default_pdo_home
        )

        with patch.dict(
            os.environ,
            {"LOCALAPPDATA": str(local_appdata), "PYTEST_CURRENT_TEST": "guard"},
            clear=True,
        ), patch.object(
            pdo_constants.sys, "platform", "win32"
        ), patch.object(
            Path, "home", side_effect=AssertionError("Path.home must not be used")
        ):
            namespace["_write_through_provider_state_to_global_root"]("openai-codex", {})

    assert persisted == []


def test_unpatched_native_windows_auth_path_falls_back_without_localappdata() -> None:
    with tempfile.TemporaryDirectory() as directory:
        user_home = Path(directory) / "user"
        with patch.dict(os.environ, {}, clear=True), patch.object(
            pdo_constants.sys, "platform", "win32"
        ), patch.object(
            pdo_constants.os.path, "expanduser", return_value=str(user_home)
        ), patch.object(
            Path, "home", side_effect=AssertionError("Path.home must not be used")
        ):
            result = pdo_constants.get_platform_default_pdo_home() / "auth.json"
    assert result == user_home / "AppData" / "Local" / "pdo" / "auth.json"


def test_posix_default_is_dot_pdo_and_ignores_hermes_home() -> None:
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory) / "home"
        forbidden = Path(directory) / "hermes"
        with patch.dict(os.environ, {"HERMES_HOME": str(forbidden)}, clear=True), patch.object(
            pdo_constants.sys, "platform", "linux"
        ), patch.object(pdo_constants.os.path, "expanduser", return_value=str(home)):
            assert pdo_constants.get_process_pdo_home() == home / ".pdo"
            assert pdo_constants.get_pdo_home() == home / ".pdo"
            assert pdo_constants.get_process_pdo_home() != forbidden


def test_pdo_home_override_is_the_exact_root() -> None:
    with tempfile.TemporaryDirectory() as directory:
        exact_root = Path(directory) / "chosen-pdo-root"
        forbidden = Path(directory) / "hermes"
        with patch.dict(
            os.environ,
            {"PDO_HOME": str(exact_root), "HERMES_HOME": str(forbidden)},
            clear=True,
        ):
            assert pdo_constants.get_process_pdo_home() == exact_root
            assert pdo_constants.get_pdo_home() == exact_root

            context_root = Path(directory) / "request-pdo-root"
            token = pdo_constants.set_pdo_home_override(context_root)
            try:
                assert pdo_constants.get_pdo_home() == context_root
                assert pdo_constants.get_process_pdo_home() == exact_root
            finally:
                pdo_constants.reset_pdo_home_override(token)


def test_well_known_director_paths_remain_beneath_pdo_home() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory) / "pdo"
        with patch.dict(os.environ, {"PDO_HOME": str(root)}, clear=True):
            paths = [
                pdo_constants.get_config_path(),
                pdo_constants.get_env_path(),
                pdo_constants.get_skills_dir(),
                pdo_constants.get_optional_skills_dir(),
                pdo_constants.get_optional_mcps_dir(),
                pdo_constants.get_state_path(),
                pdo_constants.get_memory_dir(),
                pdo_constants.get_logs_dir(),
                pdo_constants.get_pdo_dir("cache/images", "image_cache"),
                *pdo_constants.iter_pdo_node_dirs(),
            ]
        for candidate in paths:
            _assert_beneath(root, candidate)


def test_pdo_data_and_project_roots_cannot_substitute_for_director_home() -> None:
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        exact_root = base / "pdo-home"
        foreign_roots = (
            base / "api-data",
            base / "project" / ".pdo",
            base / "project" / ".pdo" / "agents",
        )
        with patch.dict(
            os.environ,
            {
                "PDO_HOME": str(exact_root),
                "PDO_DATA_DIR": str(foreign_roots[0]),
                "PDO_PROJECT_DIR": str(foreign_roots[1]),
                "PDO_AGENTS_DIR": str(foreign_roots[2]),
            },
            clear=True,
        ):
            assert pdo_constants.get_pdo_home() == exact_root
            candidates = (
                pdo_constants.get_state_path(),
                pdo_constants.get_memory_dir(),
                pdo_constants.get_logs_dir(),
                pdo_constants.get_config_path(),
                pdo_constants.get_skills_dir(),
            )
        for candidate in candidates:
            _assert_beneath(exact_root, candidate)
            for foreign_root in foreign_roots:
                try:
                    candidate.resolve().relative_to(foreign_root.resolve())
                except ValueError:
                    continue
                raise AssertionError(f"{candidate} escaped into {foreign_root}")


def test_retired_donor_defaults_are_deny_only_security_tombstones() -> None:
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        pdo_home = base / "pdo"
        local_appdata = base / "Local"
        posix_home = base / "user"
        ignored_override = base / "custom-hermes-override"
        environment = {
            "PDO_HOME": str(pdo_home),
            "LOCALAPPDATA": str(local_appdata),
            "HERMES_HOME": str(ignored_override),
        }
        with patch.dict(os.environ, environment, clear=True), patch.object(
            file_safety.Path, "home", return_value=posix_home
        ):
            retired_roots = {local_appdata / "hermes", posix_home / ".hermes"}
            assert set(file_safety._retired_donor_roots()) == retired_roots
            assert ignored_override not in retired_roots

            for retired_root in retired_roots:
                for relative in (
                    "auth.json",
                    ".anthropic_oauth.json",
                    "mcp-tokens/provider.json",
                    "state.db",
                    "sessions/old.json",
                ):
                    candidate = retired_root / relative
                    assert file_safety.get_read_block_error(str(candidate)) is not None
                    assert file_safety.get_write_denied_error(str(candidate)) is not None

            assert file_safety.get_read_block_error(str(ignored_override / "auth.json")) is None


def test_retired_windows_home_stays_denied_without_localappdata() -> None:
    with tempfile.TemporaryDirectory() as directory:
        user_home = Path(directory) / "user"
        retired_root = user_home / "AppData" / "Local" / "hermes"
        with patch.dict(os.environ, {"PDO_HOME": str(Path(directory) / "pdo")}, clear=True), patch.object(
            file_safety.Path, "home", return_value=user_home
        ):
            assert retired_root in file_safety._retired_donor_roots()
            candidate = retired_root / "auth.json"
            assert file_safety.get_read_block_error(str(candidate)) is not None
            assert file_safety.get_write_denied_error(str(candidate)) is not None

            mixed_case = user_home / "APPDATA" / "LOCAL" / "HERMES" / "auth.json"
            with patch.object(file_safety.os.path, "normcase", side_effect=lambda value: value.lower()):
                assert file_safety._is_within(str(mixed_case), str(retired_root))
                assert file_safety.get_read_block_error(str(mixed_case)) is not None
                assert file_safety.get_write_denied_error(str(mixed_case)) is not None
