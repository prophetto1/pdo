#!/usr/bin/env python3
"""Require API requirements.txt to match pyproject.toml dependencies."""
from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "services" / "api"
_REQ = re.compile(r"^([A-Za-z0-9._-]+)(\[[^\]]*\])?\s*(.*)$")


def _parse(requirement: str) -> tuple[str, str, str] | None:
    requirement = requirement.split("#", 1)[0].strip()
    if not requirement:
        return None
    match = _REQ.match(requirement)
    if not match:
        return None
    name = re.sub(r"[-_.]+", "-", match.group(1)).lower()
    extras = (match.group(2) or "").replace(" ", "").lower()
    specifier = (match.group(3) or "").replace(" ", "")
    return (name, extras, specifier)


def _load_pyproject() -> dict[str, tuple[str, str, str]]:
    with (API / "pyproject.toml").open("rb") as handle:
        data = tomllib.load(handle)
    parsed = (
        _parse(requirement)
        for requirement in data.get("project", {}).get("dependencies", [])
        if isinstance(requirement, str)
    )
    return {item[0]: item for item in parsed if item}


def _load_requirements() -> dict[str, tuple[str, str, str]]:
    parsed = (
        _parse(line)
        for line in (API / "requirements.txt").read_text("utf-8-sig").splitlines()
    )
    return {item[0]: item for item in parsed if item}


pyproject = _load_pyproject()
requirements = _load_requirements()
failures: list[str] = []

for name in sorted(set(pyproject) | set(requirements)):
    declared = pyproject.get(name)
    installed = requirements.get(name)
    if declared and not installed:
        failures.append(f'services/api/requirements.txt is missing "{name}"')
    elif installed and not declared:
        failures.append(f'services/api/pyproject.toml is missing "{name}"')
    elif declared != installed:
        failures.append(
            f'services/api dependency "{name}" differs: '
            f'pyproject has "{declared[1]}{declared[2]}", '
            f'requirements has "{installed[1]}{installed[2]}"'
        )

if failures:
    print(f"BLOCKED: {len(failures)} API dependency drift(s):", file=sys.stderr)
    for failure in failures:
        print(f"- {failure}", file=sys.stderr)
    raise SystemExit(1)

print("OK: services/api requirements.txt matches pyproject.toml dependencies.")
