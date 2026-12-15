"""Installed Hermes ACP adapter (protocol v1; longer controlled startup window)."""

from __future__ import annotations

from collections.abc import Sequence

from pdo_local_runtime.harness import AcpHarnessAdapter, resolve_executable


def resolve_installed_hermes() -> str:
    return resolve_executable(
        "PDO_LOCAL_RUNTIME_HERMES",
        (
            "hermes",
            "hermes.exe",
            "hermes.cmd",
            r"C:\Program Files\WindowsApps\NousResearchInc.HermesAgent_2026.8299.1770.0_x64__sznbd6dv1j3v4\app\resources\agent-payload\bin\hermes",
            "hermes",
        ),
    )


class HermesAcpAdapter(AcpHarnessAdapter):
    harness_kind = "hermes"
    # Installed Hermes controlled ACP session creation needs a longer bounded startup window.
    startup_timeout = 60.0

    @classmethod
    def installed(cls) -> HermesAcpAdapter:
        return cls(command=resolve_installed_hermes(), args=["acp"])

    @classmethod
    def for_command(cls, command: str, args: Sequence[str] = ()) -> HermesAcpAdapter:
        return cls(command=command, args=args)
