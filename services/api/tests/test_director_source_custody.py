"""Custody contract for the complete PDO Director donor set."""

from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path, PurePosixPath

API_ROOT = Path(__file__).resolve().parents[1]
DIRECTOR = API_ROOT / "app" / "director"
MANIFEST = DIRECTOR / "SOURCE_MANIFEST.json"
NOTICE = DIRECTOR / "NOTICE" / "LICENSE.pdo-director.txt"
PIN = "4f675cf2fc1dede6a6f951f682c3232f41c4efb7"
DONOR_REPOSITORY = "https://github.com/NousResearch/hermes-agent.git"
DONOR_IDENTITY_SHA256 = "b956100f17c820af8db773427844920028f64c067f93d1bdfc0411b871ffec51"
NOTICE_SHA256 = "821556e6336796450ab852d375117b48a4887e71d255794fd6318d99982a5ab6"
AGENTS_TOML = API_ROOT / "app" / "launch" / "agents.toml"


def _manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _repo_files() -> set[str]:
    return {
        path.relative_to(DIRECTOR).as_posix()
        for path in DIRECTOR.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    }


def test_manifest_has_exact_closed_set_and_donor_identity() -> None:
    manifest = _manifest()
    rows = manifest["files"]

    assert manifest["donor_repository"] == DONOR_REPOSITORY
    assert manifest["donor_commit"] == PIN
    assert manifest["license"] == "MIT"
    assert "hermes_cli/ and gateway/ donor trees not copied" in manifest["note"]
    assert len(rows) == 330
    assert len({row["donor_path"] for row in rows}) == 330
    assert len({row["destination"] for row in rows}) == 330
    assert all(re.fullmatch(r"[0-9a-f]{40}", row["donor_blob"]) for row in rows)
    donor_identity = "".join(
        f"{row['donor_path']}\0{row['donor_blob']}\0{row['disposition']}\n"
        for row in sorted(rows, key=lambda item: item["donor_path"])
    ).encode("utf-8")
    assert hashlib.sha256(donor_identity).hexdigest() == DONOR_IDENTITY_SHA256

    for row in rows:
        destination = row["destination"]
        normalized = PurePosixPath(destination)
        assert destination == normalized.as_posix()
        assert not normalized.is_absolute()
        assert ".." not in normalized.parts
        assert (DIRECTOR / destination).is_file()


def test_package_contains_only_manifest_members_and_custody_files() -> None:
    destinations = {row["destination"] for row in _manifest()["files"]}
    expected = destinations | {"SOURCE_MANIFEST.json", "__init__.py"}
    assert _repo_files() == expected


def test_all_nonlicense_rows_retain_exact_donor_headers() -> None:
    rows = _manifest()["files"]
    source_rows = [row for row in rows if row["donor_path"] != "LICENSE"]
    assert len(source_rows) == 329

    for row in source_rows:
        first_lines = (DIRECTOR / row["destination"]).read_text(encoding="utf-8").splitlines()[:5]
        assert first_lines[:4] == [
            "# SPDX-License-Identifier: MIT",
            "# Brought from Nous Research hermes-agent",
            f"# commit {PIN} blob {row['donor_blob']}",
            f"# original path: {row['donor_path']}",
        ]
        assert first_lines[4].startswith("# Landed in PDO director package.")


def test_notice_is_the_single_manifest_license_member() -> None:
    license_rows = [row for row in _manifest()["files"] if row["donor_path"] == "LICENSE"]
    assert license_rows == [
        {
            "donor_path": "LICENSE",
            "donor_blob": "75410e73319c72cd3e991a501c5455eb78f38375",
            "destination": "NOTICE/LICENSE.pdo-director.txt",
            "disposition": "copy-keep-layout",
        }
    ]
    notice = NOTICE.read_text(encoding="utf-8")
    canonical_notice = notice.replace("\r\n", "\n").encode("utf-8")
    assert len(canonical_notice) == 1070
    assert hashlib.sha256(canonical_notice).hexdigest() == NOTICE_SHA256
    assert "MIT License" in notice
    assert "Copyright (c) 2025 Nous Research" in notice


def test_director_is_the_only_central_agent_name() -> None:
    run_agent = DIRECTOR / "run_agent.py"
    source = run_agent.read_text(encoding="utf-8")
    class_names = {
        node.name for node in ast.walk(ast.parse(source, filename=str(run_agent))) if isinstance(node, ast.ClassDef)
    }
    assert "DirectorAgent" in class_names
    assert "AIAgent" not in class_names

    for path in DIRECTOR.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "secretary" not in text.lower()
        assert "AIAgent" not in text


def test_director_is_not_a_project_agent_profile() -> None:
    text = AGENTS_TOML.read_text(encoding="utf-8").lower()
    assert "director" not in text
    assert "secretary" not in text


def test_stdlib_units_import() -> None:
    from app.director.agent.learn_prompt import build_learn_prompt
    from app.director.tools.threat_patterns import scan_for_threats

    assert callable(build_learn_prompt)
    assert callable(scan_for_threats)
