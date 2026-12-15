"""In-memory registry of interactive terminal sessions (Phase 1).

Sessions are ephemeral: an API restart kills them (accepted risk). No
persistence, no slots — the Phase 2 agent console reuses this seam.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from pathlib import PureWindowsPath

from app.terminal import pty_backend

DEFAULT_SHELL = "powershell.exe"
MAX_SESSIONS = 8
# Host interactive shells only — block arbitrary executable paths (SEC-012).
ALLOWED_SHELL_NAMES = frozenset(
    {
        "powershell.exe",
        "powershell",
        "pwsh.exe",
        "pwsh",
        "cmd.exe",
        "cmd",
    }
)


@dataclass
class TerminalSession:
    terminal_id: str
    shell: str
    cwd: str
    cols: int
    rows: int
    proc: pty_backend.PtyBackend


class TerminalSessionManager:
    def __init__(self) -> None:
        self._sessions: dict[str, TerminalSession] = {}
        self._lock = threading.Lock()

    def create(self, *, shell: str, cwd: str, cols: int, rows: int) -> TerminalSession:
        with self._lock:
            if len(self._sessions) >= MAX_SESSIONS:
                raise RuntimeError("terminal session limit reached")
            terminal_id = uuid.uuid4().hex[:12]
            spawn_shell = _normalize_allowed_shell(shell)
            proc = pty_backend.spawn(spawn_shell, cwd, cols, rows)
            session = TerminalSession(terminal_id, spawn_shell, cwd, cols, rows, proc)
            self._sessions[terminal_id] = session
            return session

    def resize(self, terminal_id: str, cols: int, rows: int) -> None:
        with self._lock:
            session = self._sessions.get(terminal_id)
        if session is None:
            return
        session.proc.setwinsize(rows, cols)
        session.cols, session.rows = cols, rows

    def close(self, terminal_id: str) -> str:
        with self._lock:
            session = self._sessions.pop(terminal_id, None)
        if not session:
            return "absent"
        try:
            session.proc.terminate(force=True)
            return "terminated"
        except Exception:
            return "terminate_failed"

    def list_public(self) -> list[dict]:
        with self._lock:
            sessions = list(self._sessions.values())
        public_sessions: list[dict] = []
        for session in sessions:
            try:
                alive = session.proc.isalive()
            except Exception:
                alive = False
            public_sessions.append(
                {
                    "terminal_id": session.terminal_id,
                    "pid": session.proc.pid,
                    "shell": session.shell,
                    "cols": session.cols,
                    "rows": session.rows,
                    "alive": alive,
                }
            )
        return public_sessions


def _normalize_allowed_shell(shell: str) -> str:
    """Return a basename-only allowed shell or raise RuntimeError."""
    raw = (shell or DEFAULT_SHELL).strip() or DEFAULT_SHELL
    # Terminal sessions are Windows-owned even when this contract runs on a
    # Linux CI worker. Parse with Windows path semantics so a drive-qualified
    # shell path is normalized identically on both hosts.
    name = PureWindowsPath(raw).name.lower()
    aliases = {
        "powershell": "powershell.exe",
        "powershell.exe": "powershell.exe",
        "pwsh": "pwsh.exe",
        "pwsh.exe": "pwsh.exe",
        "cmd": "cmd.exe",
        "cmd.exe": "cmd.exe",
    }
    if name not in aliases:
        raise RuntimeError(
            f"shell not allowed: {name!r} "
            f"(allowed: {', '.join(sorted(ALLOWED_SHELL_NAMES))})"
        )
    return aliases[name]
