"""Public evidence for the existing native Codex compatibility binding.

The caller supplies the existing native PATH lookup result. Presence of a CLI
does not establish login, launch viability, tool support or discovered models.

Provenance/default distinctions adapt the OpenAgents ModelListResult contract:
packages/launcher/src/main/agents/model-catalog.ts at
4d8890c382ae0951ee29090ace8d292232099a3c. No Node host/probe code is copied.
The source/licensing boundary is recorded in this act's source-reuse evidence.
"""

from __future__ import annotations

from typing import Any


EXECUTION_OPTIONS_VERSION = 1


def native_codex_option(*, executable_present: bool) -> dict[str, Any]:
    """Return fresh display values; never inspect accounts or run a process."""
    return {
        "option_id": "native.openai.codex-default",
        "binding": {
            "provider": "openai",
            "connection_id": "openai-subscription",
            "connection_kind": "subscription",
            "model": "native-default",
            "variant_id": None,
            "harness_id": "codex-native",
        },
        "label": "Codex using its configured default",
        "selectable": executable_present,
        "readiness": {
            "installed": executable_present,
            "authentication": "unknown",
            "runnable": "unknown" if executable_present else "unavailable",
            "tools": "unverified",
            "reason_codes": (
                ["native.authentication_unverified", "native.tools_unverified"]
                if executable_present else ["harness.cli_not_found"]
            ),
        },
        "model_discovery": {
            "source": "builtin",
            "status": "default_only",
            "reason_code": None,
            "observed_at": None,
            "revision": "pdo.native-codex-compat.v1",
        },
    }
