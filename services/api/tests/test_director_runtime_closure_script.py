"""Focused contracts for the Director runtime-closure inventory."""

from __future__ import annotations

import ast
import importlib.util
import subprocess
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "pdo-director-runtime-closure.py"
SPEC = importlib.util.spec_from_file_location("pdo_director_runtime_closure", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _call(expression: str) -> ast.Call:
    tree = ast.parse(expression)
    call = next(node for node in ast.walk(tree) if isinstance(node, ast.Call))
    return call


def test_computed_dynamic_bare_donor_module_is_unsafe() -> None:
    assert MODULE._module_references(_call('import_module(f"gateway.{name}")')) == [
        ("gateway.<computed>", "computed-dynamic")
    ]
    assert MODULE._module_references(_call('__import__(f"tools.{name}")')) == [
        ("tools.<computed>", "computed-dynamic")
    ]


def test_non_import_f_string_is_not_a_module_reference() -> None:
    joined = ast.parse('message = f"gateway.log.{name}"').body[0].value
    assert MODULE._module_references(joined) == []


def test_unknown_or_misspelled_future_pdo_module_is_rejected() -> None:
    unknown, reviewed_without_callers = MODULE._future_contract_delta(
        {"app.director.pdo_clii.auth"},
        {"app.director.pdo_cli.auth"},
    )
    assert unknown == ["app.director.pdo_clii.auth"]
    assert reviewed_without_callers == ["app.director.pdo_cli.auth"]


def test_current_future_pdo_modules_match_the_reviewed_donor_contract() -> None:
    report = MODULE.build_report()
    assert report["reviewed_future_contract"]["reviewed_module_count"] == 83
    assert report["reviewed_future_contract"]["unknown_modules"] == []
    assert report["reviewed_future_contract"]["reviewed_without_callers"] == []
    absent = {row["root"]: row for row in report["external_dependencies"]["absent_roots"]}
    assert absent["anydoc"]["import_contexts"] == ["deferred"]
    assert absent["nemo_relay"]["import_contexts"] == ["deferred"]
    assert report["external_dependencies"]["observed_first_module_bundle_blocker"] == (
        "concurrent_log_handler"
    )


def test_semantic_closure_patch_set_matches_reviewed_tree() -> None:
    repository = SCRIPT.parents[1]
    patch_root = repository / "scripts" / "migrations" / "pdo-director-semantic-closure"
    patches = sorted(patch_root.glob("*.patch"))
    assert len(patches) == 26
    subprocess.run(
        [
            "git",
            "apply",
            "--unidiff-zero",
            "--reverse",
            "--check",
            "--",
            *map(str, patches),
        ],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
