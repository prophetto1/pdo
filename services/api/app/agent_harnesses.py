"""Server-owned registry for PDO agent execution modes.

Models and providers deliberately do not live in this registry.  They are
canonical provider-catalog data.  A harness describes only how an already
resolved provider/model target is executed.
"""

from __future__ import annotations

from dataclasses import dataclass
import shutil
from typing import Callable, Final


DIRECT_HARNESS_ID: Final = "direct"
LEGACY_DIRECT_HARNESS_ID: Final = "provider-chat"


@dataclass(frozen=True, slots=True)
class AgentHarnessDefinition:
    harness_id: str
    label: str
    cli_base: str
    launch_profile_id: str
    transport: str
    connection_kinds: tuple[str, ...]
    endpoint_profile_ids: tuple[str, ...] | None
    executable: str | None
    capabilities: dict[str, bool]

    @property
    def is_external(self) -> bool:
        return self.executable is not None


_VISIBLE_HARNESSES: tuple[AgentHarnessDefinition, ...] = (
    AgentHarnessDefinition(
        harness_id=DIRECT_HARNESS_ID,
        label="Direct model (no harness)",
        cli_base="provider-runtime",
        launch_profile_id="agent.provider-runtime",
        transport="console",
        connection_kinds=("api", "subscription_runtime"),
        endpoint_profile_ids=None,
        executable=None,
        capabilities={
            "conversation": True,
            "tools": False,
            "delegation": False,
            "director": False,
        },
    ),
    AgentHarnessDefinition(
        harness_id="codex",
        label="Codex",
        cli_base="codex",
        launch_profile_id="agent.codex",
        transport="console",
        connection_kinds=("api",),
        endpoint_profile_ids=(
            "openai.official",
            "xai.official",
            "openrouter.official",
        ),
        executable="codex",
        capabilities={
            "conversation": True,
            "tools": False,
            "delegation": False,
            "director": False,
        },
    ),
    AgentHarnessDefinition(
        harness_id="grok-build",
        label="Grok Build",
        cli_base="grok",
        launch_profile_id="agent.grok-build",
        transport="console",
        connection_kinds=("api",),
        endpoint_profile_ids=(
            "openai.official",
            "deepseek.official",
            "groq.official",
            "togetherai.official",
            "openrouter.official",
        ),
        executable="grok",
        capabilities={
            "conversation": True,
            "tools": False,
            "delegation": False,
            "director": False,
        },
    ),
    AgentHarnessDefinition(
        harness_id="openclaw",
        label="OpenClaw",
        cli_base="openclaw",
        launch_profile_id="agent.openclaw",
        transport="console",
        connection_kinds=("api",),
        endpoint_profile_ids=(
            "openai.official",
            "anthropic.official",
            "google.gemini-api",
            "xai.official",
            "deepseek.official",
            "groq.official",
            "togetherai.official",
            "openrouter.official",
        ),
        executable="openclaw",
        capabilities={
            "conversation": True,
            "tools": False,
            "delegation": False,
            "director": False,
        },
    ),
    AgentHarnessDefinition(
        harness_id="deepseek-harness",
        label="DeepSeek Harness",
        cli_base="dsh",
        launch_profile_id="agent.deepseek-harness",
        transport="console",
        connection_kinds=("api",),
        endpoint_profile_ids=(
            "openai.official",
            "deepseek.official",
            "groq.official",
            "togetherai.official",
            "openrouter.official",
        ),
        executable="dsh",
        capabilities={
            "conversation": True,
            "tools": False,
            "delegation": False,
            "director": False,
        },
    ),
)

VISIBLE_AGENT_HARNESS_IDS: Final = tuple(
    item.harness_id for item in _VISIBLE_HARNESSES
)
SERVER_OWNED_AGENT_HARNESS_IDS: Final = frozenset(
    (*VISIBLE_AGENT_HARNESS_IDS, LEGACY_DIRECT_HARNESS_ID)
)

_BY_ID: Final = {item.harness_id: item for item in _VISIBLE_HARNESSES}


def canonical_agent_harness_id(harness_id: str) -> str:
    """Normalize the hidden historical direct-provider identity."""

    value = str(harness_id or "").strip().casefold()
    return DIRECT_HARNESS_ID if value == LEGACY_DIRECT_HARNESS_ID else value


def agent_harness_definition(harness_id: str) -> AgentHarnessDefinition:
    canonical = canonical_agent_harness_id(harness_id)
    try:
        return _BY_ID[canonical]
    except KeyError as error:
        raise ValueError("unknown agent harness") from error


def agent_harness_runtime(harness_id: str) -> tuple[str, str, str]:
    definition = agent_harness_definition(harness_id)
    return (
        definition.cli_base,
        definition.launch_profile_id,
        definition.transport,
    )


def agent_harness_supports_endpoint(
    harness_id: str,
    endpoint_profile_id: str | None,
) -> bool:
    definition = agent_harness_definition(harness_id)
    return (
        definition.endpoint_profile_ids is None
        or endpoint_profile_id in definition.endpoint_profile_ids
    )


def public_agent_harnesses(
    *,
    provider_ids: tuple[str, ...],
    any_ready_target: bool,
    executable_lookup: Callable[[str], str | None] = shutil.which,
) -> list[dict[str, object]]:
    """Return the five display descriptors without inventing model authority."""

    result: list[dict[str, object]] = []
    for definition in _VISIBLE_HARNESSES:
        executable_available = (
            True
            if definition.executable is None
            else executable_lookup(definition.executable) is not None
        )
        available = any_ready_target and executable_available
        if not any_ready_target:
            reason = "No enabled, verified LLM target is ready."
            reason_codes = ["provider.no_ready_target"]
        elif not executable_available:
            reason = f"The {definition.label} CLI is not installed or not on PATH."
            reason_codes = ["harness.cli_not_found"]
        else:
            reason = None
            reason_codes = []
        result.append(
            {
                "id": definition.harness_id,
                "label": definition.label,
                "provider_ids": list(provider_ids),
                "variants": [],
                "connection_kinds": list(definition.connection_kinds),
                "available": available,
                "unavailable_reason": reason,
                "reason_codes": reason_codes,
                "capabilities": dict(definition.capabilities),
            }
        )
    return result


__all__ = [
    "AgentHarnessDefinition",
    "DIRECT_HARNESS_ID",
    "LEGACY_DIRECT_HARNESS_ID",
    "SERVER_OWNED_AGENT_HARNESS_IDS",
    "VISIBLE_AGENT_HARNESS_IDS",
    "agent_harness_definition",
    "agent_harness_runtime",
    "agent_harness_supports_endpoint",
    "canonical_agent_harness_id",
    "public_agent_harnesses",
]
