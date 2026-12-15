"""Static contract for PDO-owned module and environment namespaces."""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path

DIRECTOR = Path(__file__).resolve().parents[1] / "app" / "director"
FUTURE_PDO_ROOTS = {
    "app.director.pdo_bootstrap",
    "app.director.pdo_cli",
    "app.director.pdo_state_common",
    "app.director.pdo_state_portability",
    "app.director.pdo_state_schema",
    "app.director.pdo_state_search",
}
RETIRED_BARE_DONOR_ROOTS = {
    "acp_adapter",
    "agent",
    "cli",
    "cron",
    "gateway",
    "plugins",
    "providers",
    "run_agent",
    "tools",
    "tui_gateway",
}
SECURITY_TOMBSTONE_STRINGS = {
    (Path("agent/file_safety.py"), ".hermes"),
    (
        Path("tools/threat_patterns.py"),
        r"\$HOME/\.hermes/\.env|\~/\.hermes/\.env",
    ),
    (
        Path("tools/threat_patterns.py"),
        r"(update|modify|edit|write|change|append|add\s+to)\s+[^\n]{0,2048}\.hermes/(config\.yaml|SOUL\.md)",
    ),
}


def _trees() -> list[tuple[Path, ast.AST]]:
    return [
        (path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        for path in sorted(DIRECTOR.rglob("*.py"))
    ]


def _tree(relative: str) -> ast.AST:
    path = DIRECTOR / relative
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _literal_assignment(relative: str, name: str):
    for node in ast.walk(_tree(relative)):
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found in {relative}")


def test_no_live_hermes_import_or_dynamic_import_namespace() -> None:
    failures: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.append(node.module)
            elif isinstance(node, ast.Call) and node.args:
                function_name = ""
                if isinstance(node.func, ast.Name):
                    function_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    function_name = node.func.attr
                if function_name in {"__import__", "import_module"} and isinstance(
                    node.args[0], ast.Constant
                ) and isinstance(node.args[0].value, str):
                    modules.append(node.args[0].value)
            for module in modules:
                if "hermes" in module.lower():
                    failures.append(f"{path.relative_to(DIRECTOR)}:{node.lineno}:{module}")
    assert failures == []


def test_no_live_hermes_identifiers_environment_or_home_fallbacks() -> None:
    failures: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and "hermes" in node.id.lower():
                failures.append(f"{path.relative_to(DIRECTOR)}:{node.lineno}:name:{node.id}")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and "hermes" in node.name.lower():
                failures.append(f"{path.relative_to(DIRECTOR)}:{node.lineno}:definition:{node.name}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if "HERMES_" in node.value or ".hermes" in node.value:
                    relative = path.relative_to(DIRECTOR)
                    if (relative, node.value) not in SECURITY_TOMBSTONE_STRINGS:
                        failures.append(f"{relative}:{node.lineno}:string")
    assert failures == []


def test_no_runtime_call_reads_retired_hermes_home_environment() -> None:
    failures: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                arguments = [*node.args, *[keyword.value for keyword in node.keywords]]
                reads_retired_home = any(
                    isinstance(argument, ast.Constant) and argument.value == "HERMES_HOME"
                    for argument in arguments
                )
            elif isinstance(node, ast.Subscript):
                reads_retired_home = (
                    isinstance(node.slice, ast.Constant) and node.slice.value == "HERMES_HOME"
                )
            else:
                reads_retired_home = False
            if reads_retired_home:
                failures.append(f"{path.relative_to(DIRECTOR)}:{node.lineno}:call")
    assert failures == []


def test_runtime_module_identity_strings_use_qualified_director_namespaces() -> None:
    source = {
        path.relative_to(DIRECTOR).as_posix(): path.read_text(encoding="utf-8")
        for path in DIRECTOR.rglob("*.py")
    }
    assert 'sys.modules.get("tools.' not in "\n".join(source.values())
    assert 'sys.modules.get("gateway.' not in "\n".join(source.values())
    assert '"tui_gateway.slash_worker"' not in source["tools/mcp_tool.py"]
    assert '"tui_gateway.entry"' not in source["tools/mcp_tool.py"]
    assert 'sys.modules.get("app.director.pdo_gateway.' in "\n".join(source.values())


def test_no_retired_bare_module_identity_string_survives() -> None:
    failures: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            values: list[str] = []
            if isinstance(node, ast.Call) and node.args:
                function_name = ""
                if isinstance(node.func, ast.Name):
                    function_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    function_name = node.func.attr
                if function_name in {"__import__", "import_module", "getLogger"}:
                    first = node.args[0]
                    if isinstance(first, ast.Constant) and isinstance(first.value, str):
                        values.append(first.value)
            elif isinstance(node, ast.Compare):
                candidates = [node.left, *node.comparators]
                values.extend(
                    candidate.value
                    for candidate in candidates
                    if isinstance(candidate, ast.Constant) and isinstance(candidate.value, str)
                )
            for value in values:
                if any(value.startswith(f"{root}.") for root in RETIRED_BARE_DONOR_ROOTS):
                    failures.append(f"{path.relative_to(DIRECTOR)}:{node.lineno}:{value}")
    assert failures == []


def test_unlanded_dependencies_use_explicit_future_pdo_namespaces() -> None:
    imports: set[str] = set()
    for _, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)

    missing = {
        module
        for module in imports
        if any(module == root or module.startswith(f"{root}.") for root in FUTURE_PDO_ROOTS)
    }
    assert missing
    assert all(module.startswith("app.director.pdo") for module in missing)


def test_no_absolute_bare_donor_import_can_bind_an_unrelated_package() -> None:
    failures: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            modules: list[str] = []
            if isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules.append(node.module)
            for module in modules:
                if module.split(".", 1)[0] in RETIRED_BARE_DONOR_ROOTS:
                    failures.append(f"{path.relative_to(DIRECTOR)}:{node.lineno}:{module}")
    assert failures == []


def test_no_computed_bare_donor_module_name_can_bind_an_unrelated_package() -> None:
    registry_source = (DIRECTOR / "tools/registry.py").read_text(encoding="utf-8")
    assert 'f"tools.{path.stem}"' not in registry_source
    assert 'f"app.director.tools.{path.stem}"' in registry_source


def test_no_director_root_sys_path_injection_survives() -> None:
    failures: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr not in {"insert", "append"}:
                continue
            owner = node.func.value
            if (
                isinstance(owner, ast.Attribute)
                and isinstance(owner.value, ast.Name)
                and owner.value.id == "sys"
                and owner.attr == "path"
            ):
                failures.append(f"{path.relative_to(DIRECTOR)}:{node.lineno}")
    assert failures == []


def test_module_locator_metadata_uses_qualified_director_namespaces() -> None:
    failures: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values):
                if not (
                    isinstance(key, ast.Constant)
                    and key.value == "module"
                    and isinstance(value, ast.Constant)
                    and isinstance(value.value, str)
                ):
                    continue
                if any(value.value.startswith(f"{root}.") for root in RETIRED_BARE_DONOR_ROOTS):
                    failures.append(f"{path.relative_to(DIRECTOR)}:{value.lineno}:{value.value}")
    assert failures == []


def test_module_execution_instructions_use_qualified_director_namespaces() -> None:
    command = re.compile(
        r"python(?:3)?\s+-m\s+(?:agent|tools|run_agent|gateway|tui_gateway|cron|plugins|providers)\."
    )
    failures: list[str] = []
    for path, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and command.search(node.value):
                failures.append(f"{path.relative_to(DIRECTOR)}:{node.lineno}")
    assert failures == []


def test_runtime_identity_consumers_use_canonical_director_prefixes() -> None:
    from app.director import pdo_constants
    from app.director.agent.monitoring.gateway_health import subsystem_for_logger

    assert pdo_constants.is_first_party_module("app.director.agent.worker")
    assert pdo_constants.is_first_party_module("app.director.pdo_gateway.status")
    assert not pdo_constants.is_first_party_module("agent.worker")
    assert not pdo_constants.is_first_party_module("gateway.status")

    component_prefixes = _literal_assignment("pdo_logging.py", "COMPONENT_PREFIXES")
    assert "app.director.agent" in component_prefixes["agent"]
    assert "app.director.tools" in component_prefixes["tools"]
    assert "app.director.pdo_gateway" in component_prefixes["gateway"]
    assert "gateway" not in component_prefixes["gateway"]

    gateway_health = (DIRECTOR / "agent/monitoring/gateway_health.py").read_text(
        encoding="utf-8"
    )
    assert r"^app\.director\.pdo_gateway" in gateway_health
    assert 'name == "gateway"' not in gateway_health
    assert (
        subsystem_for_logger("app.director.pdo_gateway.platforms.telegram")
        == "platform.telegram"
    )
    assert (
        subsystem_for_logger("app.director.pdo_gateway.platforms.telegram.adapter")
        == "platform.telegram"
    )
    assert subsystem_for_logger("app.director.pdo_gateway.platforms") == "platform"
    assert subsystem_for_logger("app.director.pdo_gateway.relay.worker") == "platform.relay"


def test_qualified_plugin_roots_remain_distinct() -> None:
    registry_path = DIRECTOR / "tools/registry.py"
    spec = importlib.util.spec_from_file_location("pdo_director_registry_contract", registry_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = module._plugin_package_root

    assert (
        root("app.director.pdo_plugins.alpha.handlers")
        == "app.director.pdo_plugins.alpha"
    )
    assert (
        root("app.director.pdo_plugins.beta.handlers")
        == "app.director.pdo_plugins.beta"
    )
    assert root("pdo_plugins.alpha.handlers") == ""

    registry = module.ToolRegistry()

    def builtin() -> None:
        return None

    plugin_globals = {"__name__": "app.director.pdo_plugins.alpha.handlers"}
    plugin_handler = type(builtin)(builtin.__code__, plugin_globals, "plugin_handler")
    schema = {"type": "object", "description": "contract"}
    registry.register("same-name", "builtin", schema, builtin)
    try:
        registry.register("same-name", "plugin", schema, plugin_handler, override=True)
    except PermissionError:
        pass
    else:
        raise AssertionError("unapproved qualified plugin override was accepted")

    registry.register_plugin_override_policy("app.director.pdo_plugins.alpha", True)
    registry.register("same-name", "plugin", schema, plugin_handler, override=True)
    assert registry.get_entry("same-name").handler is plugin_handler
