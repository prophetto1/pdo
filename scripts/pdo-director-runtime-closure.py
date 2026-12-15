#!/usr/bin/env python3
"""Inventory unresolved runtime seams and unsafe donor imports in Director."""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "services" / "api"
DIRECTOR_ROOT = API_ROOT / "app" / "director"
REVIEWED_FUTURE_PATH = REPO_ROOT / "scripts" / "pdo-director-reviewed-future-modules.json"
LOCAL_TOP_LEVEL_ROOTS = {
    path.stem if path.is_file() else path.name
    for path in API_ROOT.iterdir()
    if path.is_dir() or path.suffix == ".py"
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

# These exact package-member imports rely on Python's ``from package import
# submodule`` behavior. Other members of future packages are functions,
# classes, or constants and must not be fabricated as module seams.
FUTURE_PACKAGE_MEMBERS = {
    ("app.director.pdo_cli", "kanban_db"),
    ("app.director.pdo_cli", "lifecycle"),
    ("app.director.pdo_cli", "managed_scope"),
    ("app.director.pdo_cli", "profiles"),
    ("app.director.pdo_cli", "projects_db"),
}


def _module_exists(module: str) -> bool:
    if not module.startswith("app.director"):
        return False
    candidate = API_ROOT.joinpath(*module.split("."))
    return candidate.with_suffix(".py").is_file() or (candidate / "__init__.py").is_file()


def _module_references(node: ast.AST) -> list[tuple[str, str]]:
    if isinstance(node, ast.Import):
        return [(alias.name, "import") for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        references = [(node.module, "from")]
        if node.module == "app.director":
            references.extend(
                (f"{node.module}.{alias.name}", "from-member")
                for alias in node.names
                if alias.name != "*"
            )
        else:
            references.extend(
                (f"{node.module}.{alias.name}", "from-member")
                for alias in node.names
                if (node.module, alias.name) in FUTURE_PACKAGE_MEMBERS
            )
        return references
    if isinstance(node, ast.Call) and node.args:
        function_name = ""
        if isinstance(node.func, ast.Name):
            function_name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            function_name = node.func.attr
        first = node.args[0]
        if function_name in {"__import__", "import_module"}:
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                return [(first.value, "dynamic")]
            if isinstance(first, ast.JoinedStr):
                leading = ""
                for value in first.values:
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        leading += value.value
                    else:
                        break
                root = leading.split(".", 1)[0]
                if root in RETIRED_BARE_DONOR_ROOTS:
                    return [(f"{root}.<computed>", "computed-dynamic")]
    return []


def _rows_by_module(raw: dict[str, set[tuple[str, int, str]]]) -> list[dict]:
    return [
        {
            "module": module,
            "callers": [
                {"path": path, "line": line, "kind": kind}
                for path, line, kind in sorted(callers)
            ],
        }
        for module, callers in sorted(raw.items())
    ]


def _import_context(node: ast.AST, parents: dict[int, ast.AST]) -> str:
    """Classify whether importing this node runs eagerly, guarded, or deferred."""

    current = node
    guarded = False
    while id(current) in parents:
        current = parents[id(current)]
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return "deferred"
        if isinstance(current, (ast.Try, ast.TryStar, ast.If)):
            guarded = True
    return "module_guarded" if guarded else "module_unconditional"


def _external_root_available(root: str) -> bool:
    try:
        return importlib.util.find_spec(root) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _external_dependency_rows(
    raw: dict[str, set[tuple[str, int, str]]],
) -> tuple[list[dict], list[str]]:
    rows = []
    installed = []
    for root, callers in sorted(raw.items()):
        if _external_root_available(root):
            installed.append(root)
            continue
        caller_rows = [
            {"path": path, "line": line, "context": context}
            for path, line, context in sorted(callers)
        ]
        rows.append(
            {
                "root": root,
                "caller_file_count": len({row["path"] for row in caller_rows}),
                "import_contexts": sorted({row["context"] for row in caller_rows}),
                "callers": caller_rows,
            }
        )
    return rows, installed


def _load_reviewed_future_modules() -> tuple[set[str], dict]:
    payload = json.loads(REVIEWED_FUTURE_PATH.read_text(encoding="utf-8"))
    modules = payload.get("modules")
    if payload.get("schema_version") != 1 or not isinstance(modules, list):
        raise ValueError("Reviewed future-module contract must be schema version 1")
    if modules != sorted(modules) or len(modules) != len(set(modules)):
        raise ValueError("Reviewed future-module contract must be sorted and unique")
    if any(not isinstance(module, str) or not module.startswith("app.director.pdo_") for module in modules):
        raise ValueError("Reviewed future-module contract contains an invalid module")
    return set(modules), payload


def _future_contract_delta(
    discovered: set[str], reviewed: set[str]
) -> tuple[list[str], list[str]]:
    return sorted(discovered - reviewed), sorted(reviewed - discovered)


def build_report(reviewed_future_modules: set[str] | None = None) -> dict:
    future_pdo: dict[str, set[tuple[str, int, str]]] = defaultdict(set)
    unsafe_bare_donor: dict[str, set[tuple[str, int, str]]] = defaultdict(set)
    unresolved_internal: dict[str, set[tuple[str, int, str]]] = defaultdict(set)
    retired_imports: list[dict] = []
    external_roots: dict[str, set[tuple[str, int, str]]] = defaultdict(set)
    python_files = sorted(DIRECTOR_ROOT.rglob("*.py"))

    for source_path in python_files:
        relative_path = source_path.relative_to(REPO_ROOT).as_posix()
        tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
        parents = {
            id(child): parent
            for parent in ast.walk(tree)
            for child in ast.iter_child_nodes(parent)
        }
        for node in ast.walk(tree):
            for module, kind in _module_references(node):
                reference = (relative_path, getattr(node, "lineno", 0), kind)
                lowered = module.lower()
                if "hermes" in lowered:
                    retired_imports.append(
                        {"module": module, "path": relative_path, "line": reference[1], "kind": kind}
                    )
                if module.startswith("app.director.pdo_") and not _module_exists(module):
                    future_pdo[module].add(reference)
                elif module.startswith("app.director") and not _module_exists(module):
                    unresolved_internal[module].add(reference)
                if module.split(".", 1)[0] in RETIRED_BARE_DONOR_ROOTS:
                    unsafe_bare_donor[module].add(reference)
                root = module.split(".", 1)[0]
                if (
                    root not in sys.stdlib_module_names
                    and root not in LOCAL_TOP_LEVEL_ROOTS
                    and root not in RETIRED_BARE_DONOR_ROOTS
                    and not module.startswith("app.director")
                ):
                    external_roots[root].add(
                        (relative_path, getattr(node, "lineno", 0), _import_context(node, parents))
                    )

    pdo_files = {path for callers in future_pdo.values() for path, _, _ in callers}
    unsafe_files = {path for callers in unsafe_bare_donor.values() for path, _, _ in callers}
    unresolved_files = {path for callers in unresolved_internal.values() for path, _, _ in callers}
    if reviewed_future_modules is None:
        reviewed_future_modules, reviewed_payload = _load_reviewed_future_modules()
    else:
        reviewed_payload = {"donor_root_mapping": {}}
    unknown_future, reviewed_without_callers = _future_contract_delta(
        set(future_pdo), reviewed_future_modules
    )
    absent_external, installed_external = _external_dependency_rows(external_roots)
    absent_external_files = {
        caller["path"]
        for row in absent_external
        for caller in row["callers"]
    }
    return {
        "schema_version": 4,
        "director_root": DIRECTOR_ROOT.relative_to(REPO_ROOT).as_posix(),
        "python_file_count": len(python_files),
        "future_pdo": {
            "distinct_modules": len(future_pdo),
            "caller_files": len(pdo_files),
            "modules": _rows_by_module(future_pdo),
        },
        "reviewed_future_contract": {
            "path": REVIEWED_FUTURE_PATH.relative_to(REPO_ROOT).as_posix(),
            "reviewed_module_count": len(reviewed_future_modules),
            "donor_root_mapping": reviewed_payload.get("donor_root_mapping", {}),
            "unknown_modules": unknown_future,
            "reviewed_without_callers": reviewed_without_callers,
        },
        "unsafe_bare_donor": {
            "distinct_modules": len(unsafe_bare_donor),
            "caller_files": len(unsafe_files),
            "modules": _rows_by_module(unsafe_bare_donor),
        },
        "unresolved_internal": {
            "distinct_modules": len(unresolved_internal),
            "caller_files": len(unresolved_files),
            "modules": _rows_by_module(unresolved_internal),
        },
        "combined": {
            "caller_files": len(pdo_files),
        },
        "external_dependencies": {
            "probe_runtime": f"python-{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "scope": "static Director imports; absence is evaluated without importing targets",
            "absent_distinct_roots": len(absent_external),
            "absent_caller_files": len(absent_external_files),
            "absent_roots": absent_external,
            "installed_referenced_roots": installed_external,
            "observed_first_module_bundle_blocker": (
                "concurrent_log_handler"
                if any(row["root"] == "concurrent_log_handler" for row in absent_external)
                else None
            ),
        },
        "retired_hermes_imports": retired_imports,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    arguments = parser.parse_args()
    output = (REPO_ROOT / arguments.output).resolve()
    output.relative_to(REPO_ROOT.resolve())

    report = build_report()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "schema_version": report["schema_version"],
                "director_root": report["director_root"],
                "python_file_count": report["python_file_count"],
                "combined": report["combined"],
                "retired_hermes_import_count": len(report["retired_hermes_imports"]),
            }
        )
    )
    print(
        json.dumps(
            {
                "future_pdo_distinct_modules": report["future_pdo"]["distinct_modules"],
                "future_pdo_caller_files": report["future_pdo"]["caller_files"],
                "unknown_future_pdo_modules": len(
                    report["reviewed_future_contract"]["unknown_modules"]
                ),
                "reviewed_future_modules_without_callers": len(
                    report["reviewed_future_contract"]["reviewed_without_callers"]
                ),
                "unsafe_bare_donor_distinct_modules": report["unsafe_bare_donor"]["distinct_modules"],
                "unsafe_bare_donor_caller_files": report["unsafe_bare_donor"]["caller_files"],
                "unresolved_internal_distinct_modules": report["unresolved_internal"]["distinct_modules"],
                "unresolved_internal_caller_files": report["unresolved_internal"]["caller_files"],
                "absent_external_distinct_roots": report["external_dependencies"]["absent_distinct_roots"],
                "absent_external_caller_files": report["external_dependencies"]["absent_caller_files"],
            }
        )
    )
    return (
        1
        if report["retired_hermes_imports"]
        or report["unsafe_bare_donor"]["distinct_modules"]
        or report["unresolved_internal"]["distinct_modules"]
        or report["reviewed_future_contract"]["unknown_modules"]
        or report["reviewed_future_contract"]["reviewed_without_callers"]
        else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
