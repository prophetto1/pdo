"""Ephemeral process identity for CLI agent instances.

Durable agent identity lives on agent_definitions / registry name.
This module only resolves OS process identity for invoker bindings:

- process_id: the wrapper/bridge PID (always known as os.getpid() in wrapper)
- vscode_pid: optional VS Code-family host PID (env VSCODE_PID, or parent walk on Windows)

VS Code PID is not authentication and must not replace agent tokens or room scope.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any, Mapping, Sequence

_VSCODE_PROCESS_NAMES = {
    "code",
    "code.exe",
    "code-insiders",
    "code-insiders.exe",
    "code - insiders",
    "code - insiders.exe",
}


def parse_positive_pid(value: Any) -> int | None:
    if value is None or value is False:
        return None
    try:
        pid = int(value)
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def resolve_vscode_pid(
    *,
    environ: Mapping[str, str] | None = None,
    current_pid: int | None = None,
    process_snapshot: Sequence[Mapping[str, Any]] | None = None,
) -> int | None:
    """Resolve a VS Code-family host PID when available.

    Preference order:
    1. VSCODE_PID / PDO_VSCODE_PID env (explicit operator/launcher bind)
    2. Parent-chain walk on a provided process snapshot (Windows CIM shape)
    """
    env = environ if environ is not None else os.environ
    for key in ("VSCODE_PID", "PDO_VSCODE_PID"):
        parsed = parse_positive_pid(str(env.get(key, "")).strip() or None)
        if parsed is not None:
            return parsed

    if process_snapshot is None or current_pid is None:
        return None

    processes = {
        int(row["process_id"]): {
            "parent_process_id": int(row.get("parent_process_id") or 0),
            "name": str(row.get("name") or "").casefold(),
        }
        for row in process_snapshot
        if row.get("process_id") is not None
    }
    pid = int(current_pid)
    visited: set[int] = set()
    while pid > 0 and pid not in visited:
        visited.add(pid)
        process = processes.get(pid)
        if process is None:
            break
        if process["name"] in _VSCODE_PROCESS_NAMES:
            return pid
        pid = int(process["parent_process_id"])
    return None


def windows_process_snapshot() -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    command = (
        "Get-CimInstance Win32_Process | ForEach-Object { "
        "[pscustomobject]@{process_id=[int]$_.ProcessId; "
        "parent_process_id=[int]$_.ParentProcessId; name=[string]$_.Name} "
        "} | ConvertTo-Json -Compress"
    )
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", command],
            capture_output=True,
            check=True,
            encoding="utf-8",
            errors="replace",
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    payload = json.loads(completed.stdout or "[]")
    return payload if isinstance(payload, list) else [payload]


def resolve_local_process_binding(
    *,
    environ: Mapping[str, str] | None = None,
    current_pid: int | None = None,
) -> dict[str, int | None]:
    env = environ if environ is not None else os.environ
    process_id = parse_positive_pid(current_pid if current_pid is not None else os.getpid())
    snapshot = windows_process_snapshot() if os.name == "nt" else []
    vscode_pid = resolve_vscode_pid(
        environ=env,
        current_pid=process_id,
        process_snapshot=snapshot or None,
    )
    return {"process_id": process_id, "vscode_pid": vscode_pid}
