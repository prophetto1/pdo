"""Installed Codex ACP harness adapter (pinned acpx prerequisite)."""

from __future__ import annotations

from collections.abc import Sequence

from pdo_local_runtime.harness import AcpHarnessAdapter, resolve_executable


def resolve_codex_acp_server() -> str:
    """Resolve the pinned native Codex ACP server (not the acpx CLI client)."""
    return resolve_executable("PDO_LOCAL_RUNTIME_CODEX_ACP", ("codex-acp", "codex-acp.cmd"))


class CodexAcpAdapter(AcpHarnessAdapter):
    harness_kind = "codex"
    startup_timeout = 30.0

    @classmethod
    def installed(cls) -> CodexAcpAdapter:
        return cls(command=resolve_codex_acp_server(), args=[])

    @classmethod
    def for_command(cls, command: str, args: Sequence[str] = ()) -> CodexAcpAdapter:
        return cls(command=command, args=args)
