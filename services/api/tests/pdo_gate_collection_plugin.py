"""Pytest collection receipt plugin for the Windows Dev gate lane.

Loaded explicitly with `-p tests.pdo_gate_collection_plugin` by the checked-in
runner. Records the finalized collection after pytest selection (session.items)
plus every item deselected by pytest plugins/-k/-m, so a narrowed full run is
visible and rejected by the classifier. Ordinary direct/CI runs are unaffected
when PDO_GATE_COLLECTION_PATH is absent.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

_STATE: dict[str, object] = {}


def _split_nodeid(nodeid: str) -> tuple[str, str]:
    normalized = nodeid.replace("\\", "/")
    file_part, sep, rest = normalized.partition("::")
    module = file_part[:-3].replace("/", ".") if file_part.endswith(".py") else file_part.replace("/", ".")
    if not sep:
        return module, normalized
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    index = 0
    while index < len(rest):
        char = rest[index]
        if char == "[":
            depth += 1
            buf.append(char)
            index += 1
            continue
        if char == "]" and depth > 0:
            depth -= 1
            buf.append(char)
            index += 1
            continue
        if depth == 0 and rest.startswith("::", index):
            parts.append("".join(buf))
            buf = []
            index += 2
            continue
        buf.append(char)
        index += 1
    parts.append("".join(buf))
    if len(parts) == 1:
        return module, parts[0]
    return f"{module}.{'.'.join(parts[:-1])}", parts[-1]


def pytest_configure(config):
    _STATE.clear()
    _STATE["collected_nodeids"] = []
    _STATE["deselected_nodeids"] = []
    _STATE["collection_finish_written"] = False


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    _STATE["collected_nodeids"] = [str(getattr(item, "nodeid", "")) for item in items]


def pytest_deselected(items):
    deselected = _STATE.setdefault("deselected_nodeids", [])
    for item in items:
        deselected.append(str(getattr(item, "nodeid", "")))


def pytest_collection_finish(session):
    output = os.environ.get("PDO_GATE_COLLECTION_PATH", "").strip()
    if not output:
        return
    nodes = []
    for item in session.items:
        nodeid = str(getattr(item, "nodeid", ""))
        classname, name = _split_nodeid(nodeid)
        nodes.append({"nodeid": nodeid, "classname": classname, "name": name})
    deselected = list(_STATE.get("deselected_nodeids", []))
    collected = list(_STATE.get("collected_nodeids", []))
    args_source = getattr(session.config, "args_source", None)
    args_source_name = (
        getattr(args_source, "name", None) or str(args_source)
        if args_source is not None
        else None
    )
    args_source_value = getattr(args_source, "value", None) if args_source is not None else None
    payload = {
        "selection": os.environ.get("PDO_GATE_SELECTION", "").strip(),
        "node_count": len(nodes),
        "nodes": nodes,
        "nodes_sha256": hashlib.sha256(
            json.dumps(nodes, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "deselected_count": len(deselected),
        "deselected_nodeids": deselected,
        "deselected_sha256": hashlib.sha256(
            json.dumps(deselected, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "collected_before_selection_count": len(collected),
        "collection_finalized": True,
        "args_source_name": args_source_name,
        "args_source_value": args_source_value,
        "positional_test_targets": [
            str(target) for target in getattr(session.config, "args", []) if str(target).strip()
        ],
        "keyword_expression": str(getattr(session.config.option, "keyword", "") or ""),
        "mark_expression": str(getattr(session.config.option, "markexpr", "") or ""),
    }
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temp, path)
    _STATE["collection_finish_written"] = True
