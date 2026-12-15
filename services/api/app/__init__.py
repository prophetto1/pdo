"""Backend package boundary with lazy compatibility exports.

Importing a process-specific ``app.*`` module must not initialize the FastAPI
runtime. Legacy names that historically came from :mod:`app.main` remain
available on first access without coupling independent process roles to it.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any


__all__ = [
    "app",
    "agents",
    "broadcast",
    "broadcast_agents",
    "broadcast_clear",
    "broadcast_hats",
    "broadcast_job",
    "broadcast_locked",
    "broadcast_rule",
    "broadcast_schedule",
    "broadcast_session",
    "broadcast_settings",
    "broadcast_status",
    "broadcast_todo_update",
    "broadcast_typing",
    "pdo_version",
    "clear_agent_hat",
    "configure",
    "jobs",
    "locked",
    "registry",
    "room_settings",
    "router",
    "rules",
    "schedules",
    "session_engine",
    "session_store",
    "set_agent_hat",
    "set_event_loop",
    "store",
    "summaries",
    "terminal_snapshots",
    "terminal_snapshots_lock",
]

_MAIN_EXPORTS = frozenset(__all__)


def __getattr__(name: str) -> Any:
    if name not in _MAIN_EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    main_module = import_module(".main", __name__)
    value = getattr(main_module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | _MAIN_EXPORTS)
