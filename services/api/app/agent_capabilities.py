"""Server-owned Create Agent capability catalog and runtime resolution.

The browser receives only safe, displayable identities and compatibility data.
Executable names, launch profiles, transports, environment, and credentials stay
inside this server boundary.
"""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable, Sequence
import shutil
from typing import Any

from app.agent_harnesses import (
    SERVER_OWNED_AGENT_HARNESS_IDS,
    agent_harness_runtime,
    public_agent_harnesses,
)
from app.native_runtime_readiness import EXECUTION_OPTIONS_VERSION, native_codex_option


CATALOG_VERSION = 1

_PROVIDERS: tuple[dict[str, Any], ...] = (
    {"id": "openai", "label": "OpenAI", "available": True, "unavailable_reason": None},
    {
        "id": "anthropic",
        "label": "Anthropic",
        "available": False,
        "unavailable_reason": "The Claude Code runtime adapter is not available yet.",
    },
    {
        "id": "xai",
        "label": "SpaceX / xAI",
        "available": False,
        "unavailable_reason": "Grok Build does not yet have a proven launch contract.",
    },
)

_CONNECTIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "openai-subscription",
        "provider_id": "openai",
        "label": "Subscription",
        "kind": "subscription",
        "available": True,
        "unavailable_reason": None,
    },
    {
        "id": "openai-api",
        "provider_id": "openai",
        "label": "API",
        "kind": "api",
        "available": False,
        "unavailable_reason": "No supported OpenAI API harness is available yet.",
    },
    {
        "id": "anthropic-subscription",
        "provider_id": "anthropic",
        "label": "Subscription",
        "kind": "subscription",
        "available": False,
        "unavailable_reason": "The Claude Code runtime adapter is not available yet.",
    },
    {
        "id": "anthropic-api",
        "provider_id": "anthropic",
        "label": "API",
        "kind": "api",
        "available": False,
        "unavailable_reason": "No supported Anthropic API harness is available yet.",
    },
    {
        "id": "xai-subscription",
        "provider_id": "xai",
        "label": "Subscription",
        "kind": "subscription",
        "available": False,
        "unavailable_reason": "Grok Build does not yet have a proven launch contract.",
    },
    {
        "id": "xai-api",
        "provider_id": "xai",
        "label": "API",
        "kind": "api",
        "available": False,
        "unavailable_reason": "No supported xAI API harness is available yet.",
    },
)

_MODELS: tuple[dict[str, Any], ...] = (
    {
        "id": "native-default",
        "label": "Default",
        "provider_ids": ["openai"],
        "available": True,
        "unavailable_reason": None,
    },
    {
        "id": "gpt-4o",
        "label": "GPT-4o",
        "provider_ids": ["openai"],
        "available": False,
        "unavailable_reason": "The Codex adapter currently exposes only its native default model.",
    },
    {
        "id": "gpt-4o-mini",
        "label": "GPT-4o Mini",
        "provider_ids": ["openai"],
        "available": False,
        "unavailable_reason": "The Codex adapter currently exposes only its native default model.",
    },
    {
        "id": "claude-sonnet-4-20250514",
        "label": "Claude Sonnet 4",
        "provider_ids": ["anthropic"],
        "available": False,
        "unavailable_reason": "The Claude Code runtime adapter is not available yet.",
    },
    {
        "id": "claude-opus-4-20250514",
        "label": "Claude Opus 4",
        "provider_ids": ["anthropic"],
        "available": False,
        "unavailable_reason": "The Claude Code runtime adapter is not available yet.",
    },
    {
        "id": "grok-3",
        "label": "Grok 3",
        "provider_ids": ["xai"],
        "available": False,
        "unavailable_reason": "Grok Build does not yet have a proven launch contract.",
    },
    {
        "id": "grok-4",
        "label": "Grok 4",
        "provider_ids": ["xai"],
        "available": False,
        "unavailable_reason": "Grok Build does not yet have a proven launch contract.",
    },
)

_HARNESSES: tuple[dict[str, Any], ...] = (
    {
        "id": "codex-native",
        "label": "Codex",
        "provider_ids": ["openai"],
        "connection_kinds": ["subscription"],
        "available": True,
        "unavailable_reason": None,
    },
    {
        "id": "claude-code-native",
        "label": "Claude Code",
        "provider_ids": ["anthropic"],
        "connection_kinds": ["subscription"],
        "available": False,
        "unavailable_reason": "The Claude Code runtime adapter is not available yet.",
    },
    {
        "id": "grok-build",
        "label": "Grok Build",
        "provider_ids": ["xai"],
        "connection_kinds": ["subscription"],
        "available": False,
        "unavailable_reason": "Grok Build does not yet have a proven launch contract.",
    },
    {
        "id": "direct-api",
        "label": "Direct API",
        "provider_ids": ["openai", "anthropic", "xai"],
        "connection_kinds": ["api"],
        "available": False,
        "unavailable_reason": "The direct API runtime adapter is not available yet.",
    },
    {
        "id": "pydantic-ai",
        "label": "Pydantic AI",
        "provider_ids": ["openai", "anthropic", "xai"],
        "connection_kinds": ["api"],
        "available": False,
        "unavailable_reason": "The PDO runtime adapter is not available yet.",
    },
    {
        "id": "hermes",
        "label": "Hermes",
        "provider_ids": ["openai", "anthropic", "xai"],
        "connection_kinds": ["subscription", "api"],
        "available": False,
        "unavailable_reason": "The PDO runtime adapter is not available yet.",
    },
)

_RUNTIME_BY_HARNESS: dict[str, tuple[str, str, str]] = {
    "codex-native": ("codex", "agent.codex", "console"),
}


@dataclass(frozen=True)
class ResolvedAgentRuntime:
    provider_id: str
    connection_id: str
    connection_kind: str
    model_id: str
    variant_id: str | None
    harness_id: str
    cli_base: str
    launch_profile_id: str
    transport: str


def public_agent_capability_catalog(
    *, executable_lookup: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Return fresh public values so callers cannot mutate catalog constants."""

    lookup = executable_lookup if executable_lookup is not None else shutil.which
    return {
        "catalog_version": CATALOG_VERSION,
        "execution_options_version": EXECUTION_OPTIONS_VERSION,
        "execution_options": [native_codex_option(
            executable_present=lookup(_RUNTIME_BY_HARNESS["codex-native"][0]) is not None,
        )],
        "providers": [dict(item) for item in _PROVIDERS],
        "connections": [dict(item) for item in _CONNECTIONS],
        "models": [{**item, "provider_ids": list(item["provider_ids"])} for item in _MODELS],
        "harnesses": public_agent_harnesses(
            provider_ids=tuple(item["id"] for item in _PROVIDERS),
            any_ready_target=True,
            executable_lookup=lookup,
        ),
    }


def composed_agent_capability_catalog(
    *,
    catalog: Any,
    organization_id: str,
    connections: Sequence[Any],
    target_policies: Sequence[Any],
    readiness: Callable[[Any, Any], Any],
    executable_lookup: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Project the canonical catalog into the deprecated Agent Builder contract.

    This facade is deliberately bounded. New clients use the paginated provider
    catalog and connection APIs; this response exists only while old Agent
    Builder consumers migrate. Availability comes from the current readiness
    projection, never from catalog membership alone.
    """

    lookup = executable_lookup if executable_lookup is not None else shutil.which
    llm_connections = tuple(
        connection
        for connection in connections
        if connection.organization_id == organization_id and "llm" in connection.capabilities
    )

    readiness_by_target: dict[tuple[str, str, str | None], dict[str, Any]] = {}
    target_descriptors: dict[tuple[str, str, str | None], Any] = {}
    enabled_targets = sorted(
        (
            policy.target
            for policy in target_policies
            if policy.organization_id == organization_id
            and policy.enabled
            and policy.target.capability == "llm"
        ),
        key=lambda target: (
            target.provider_id,
            target.model_id,
            target.variant_id or "",
        ),
    )
    truncated = len(enabled_targets) > 100
    for target in enabled_targets[:100]:
        try:
            descriptor = catalog.get_target(target)
        except LookupError:
            continue
        target = descriptor.target
        key = (target.provider_id, target.model_id, target.variant_id)
        target_descriptors[key] = descriptor
        projections: dict[str, Any] = {}
        for connection in llm_connections:
            if connection.provider_id != target.provider_id:
                continue
            try:
                projections[connection.public_id] = readiness(connection, target)
            except (LookupError, ValueError):
                continue
        readiness_by_target[key] = projections

    provider_ids = sorted(
        {key[0] for key in target_descriptors}
        | {connection.provider_id for connection in llm_connections}
    )
    providers = []
    for provider_id in provider_ids:
        provider = catalog.provider(provider_id)
        if provider is None:
            continue
        matching = [
            projection
            for (provider_id, _model_id, _variant_id), projections in readiness_by_target.items()
            if provider_id == provider.provider_id
            for projection in projections.values()
        ]
        available = any(item.runtime_verified for item in matching)
        reasons = sorted(
            {reason for item in matching for reason in item.reason_codes}
            or ({"provider.no_ready_target"} if not available else set())
        )
        if available:
            reasons = []
        providers.append(
            {
                "id": provider.provider_id,
                "label": provider.display_name,
                "available": available,
                "unavailable_reason": None
                if available
                else "No enabled, verified target is ready.",
                "reason_codes": reasons,
            }
        )

    connection_values = []
    for connection in llm_connections:
        matching = [
            projection
            for (provider_id, _model_id, _variant_id), projections in readiness_by_target.items()
            if provider_id == connection.provider_id
            for public_id, projection in projections.items()
            if public_id == connection.public_id
        ]
        available = any(item.runtime_verified for item in matching)
        reasons = sorted(
            {reason for item in matching for reason in item.reason_codes}
            or ({"provider.connection_has_no_ready_target"} if not available else set())
        )
        if available:
            reasons = []
        connection_values.append(
            {
                "id": connection.public_id,
                "provider_id": connection.provider_id,
                "label": connection.label,
                "kind": connection.connection_kind,
                "available": available,
                "unavailable_reason": None
                if available
                else "No enabled, verified target is ready.",
                "reason_codes": reasons,
            }
        )

    models_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    any_ready_target = False
    for key, descriptor in target_descriptors.items():
        provider_id, model_id, variant_id = key
        projections = tuple(readiness_by_target[key].values())
        available = any(item.runtime_verified for item in projections)
        any_ready_target = any_ready_target or available
        reasons = sorted(
            {reason for item in projections for reason in item.reason_codes}
            or ({"provider.target_not_ready"} if not available else set())
        )
        if available:
            reasons = []
        model_key = (provider_id, model_id)
        value = models_by_key.setdefault(
            model_key,
            {
                "id": model_id,
                "label": str(descriptor.descriptor.get("display_name") or model_id),
                "provider_ids": [provider_id],
                "variants": [],
                "available": False,
                "unavailable_reason": "No enabled, verified target is ready.",
                "reason_codes": set(),
            },
        )
        if variant_id is not None:
            value["variants"].append(variant_id)
        value["available"] = bool(value["available"] or available)
        value["reason_codes"].update(reasons)
    models = []
    for value in models_by_key.values():
        value["variants"].sort()
        value["reason_codes"] = sorted(value["reason_codes"])
        if value["available"]:
            value["unavailable_reason"] = None
        models.append(value)

    return {
        "catalog_version": CATALOG_VERSION,
        "execution_options_version": EXECUTION_OPTIONS_VERSION,
        "execution_options": [native_codex_option(
            executable_present=lookup(_RUNTIME_BY_HARNESS["codex-native"][0]) is not None,
        )],
        "catalog_composition_revision": catalog.composition_revision(),
        "providers": providers,
        "connections": connection_values,
        "models": models,
        "harnesses": public_agent_harnesses(
            provider_ids=tuple(item["id"] for item in providers),
            any_ready_target=any_ready_target,
            executable_lookup=lookup,
        ),
        "truncated": truncated,
        "deprecation": {
            "deprecated": True,
            "replacement_paths": [
                "/api/organizations/{organization_public_id}/provider-catalog/providers",
                "/api/organizations/{organization_public_id}/provider-catalog/targets",
                "/api/organizations/{organization_public_id}/provider-connections",
            ],
        },
    }


def _by_id(items: tuple[dict[str, Any], ...], value: str, label: str) -> dict[str, Any]:
    match = next((item for item in items if item["id"] == value), None)
    if match is None:
        raise ValueError(f"unknown {label}")
    return match


def _resolve_known_agent_runtime(
    *,
    provider_id: str,
    connection_id: str,
    model_id: str,
    harness_id: str,
) -> tuple[
    ResolvedAgentRuntime,
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
    dict[str, Any],
]:
    """Resolve a known mapping without applying current create-time availability."""

    provider = _by_id(_PROVIDERS, provider_id, "provider")
    connection = _by_id(_CONNECTIONS, connection_id, "connection")
    model = _by_id(_MODELS, model_id, "model")
    harness = _by_id(_HARNESSES, harness_id, "harness")

    if connection["provider_id"] != provider_id:
        raise ValueError("connection is not available for the selected provider")
    if provider_id not in model["provider_ids"]:
        raise ValueError("model is not available for the selected provider")
    if provider_id not in harness["provider_ids"]:
        raise ValueError("harness is not available for the selected provider")
    if connection["kind"] not in harness["connection_kinds"]:
        raise ValueError("harness is not available for the selected connection")

    runtime = _RUNTIME_BY_HARNESS.get(harness_id)
    if runtime is None:
        raise ValueError("harness has no server runtime mapping")
    cli_base, launch_profile_id, transport = runtime
    resolved = ResolvedAgentRuntime(
        provider_id=provider_id,
        connection_id=connection_id,
        connection_kind=str(connection["kind"]),
        model_id=model_id,
        variant_id=None,
        harness_id=harness_id,
        cli_base=cli_base,
        launch_profile_id=launch_profile_id,
        transport=transport,
    )
    return resolved, provider, connection, model, harness


def resolve_agent_runtime(
    *,
    provider_id: str,
    connection_id: str,
    model_id: str,
    harness_id: str,
) -> ResolvedAgentRuntime:
    """Validate one visible selection and return its private runtime mapping."""

    resolved, provider, connection, model, harness = _resolve_known_agent_runtime(
        provider_id=provider_id,
        connection_id=connection_id,
        model_id=model_id,
        harness_id=harness_id,
    )

    if not provider["available"]:
        raise ValueError(str(provider["unavailable_reason"] or "provider is unavailable"))
    if not connection["available"]:
        raise ValueError(str(connection["unavailable_reason"] or "connection is unavailable"))
    if not model["available"]:
        raise ValueError(str(model["unavailable_reason"] or "model is unavailable"))
    if not harness["available"]:
        raise ValueError(str(harness["unavailable_reason"] or "harness is unavailable"))
    return resolved


def _is_legacy_profile_id(value: str) -> bool:
    return value == "legacy" or value.startswith("legacy.")


def is_legacy_agent_profile(connection_id: str, harness_id: str) -> bool:
    """Return whether both safe IDs explicitly opt into the v1 compatibility path."""

    return _is_legacy_profile_id(connection_id) and _is_legacy_profile_id(harness_id)


_LEGACY_RUNTIME_PROFILES: frozenset[tuple[str, str, str, str]] = frozenset(
    {
        ("openai", "api", "agent.api", "console"),
        ("openai", "api", "agent.openai", "console"),
        ("openai", "codex", "agent.codex", "console"),
        ("codex", "codex", "agent.codex", "console"),
        ("anthropic", "claude", "agent.anthropic", "console"),
        # The legacy store normalized xAI's default CLI base to the shared
        # direct-API profile before persisting it. Keep that exact historical
        # shape readable while new agents use canonical provider connections.
        ("xai", "api", "agent.api", "console"),
        ("xai", "grok", "agent.grok", "console"),
        ("grok", "grok", "agent.grok", "console"),
    }
)


def _validate_legacy_agent_runtime(
    *,
    provider_id: str,
    connection_id: str,
    connection_kind: str,
    harness_id: str,
    cli_base: str,
    launch_profile_id: str,
    transport: str,
) -> None:
    """Accept only the finite historical runtime shapes emitted before profile IDs.

    Legacy IDs are compatibility markers, not an escape hatch for arbitrary
    executable metadata. Exact ``legacy`` IDs represent manifests that omitted
    the additive profile fields. Derived ``legacy.*`` IDs must be the canonical
    values previously generated by the database store.
    """

    exact_legacy = connection_id == "legacy" and harness_id == "legacy"
    derived_legacy = (
        connection_id == f"legacy.{provider_id}.{connection_kind}"
        and harness_id == f"legacy.{cli_base}"
    )
    if exact_legacy:
        if connection_kind != "legacy":
            raise ValueError("an unversioned legacy profile must use the legacy connection kind")
    elif derived_legacy:
        if connection_kind not in {"subscription", "api"}:
            raise ValueError("a derived legacy profile must use its canonical connection kind")
    else:
        raise ValueError("legacy profile identities do not match the historical canonical form")

    if (provider_id, cli_base, launch_profile_id, transport) not in _LEGACY_RUNTIME_PROFILES:
        raise ValueError("legacy runtime configuration is not a recognized historical profile")


def validate_persisted_agent_runtime(
    *,
    provider_id: str,
    connection_id: str,
    connection_kind: str,
    model_id: str,
    variant_id: str | None = None,
    harness_id: str,
    cli_base: str,
    launch_profile_id: str,
    transport: str,
) -> ResolvedAgentRuntime | None:
    """Require non-legacy persisted state to equal the server-owned runtime mapping."""

    if is_legacy_agent_profile(connection_id, harness_id):
        _validate_legacy_agent_runtime(
            provider_id=provider_id,
            connection_id=connection_id,
            connection_kind=connection_kind,
            harness_id=harness_id,
            cli_base=cli_base,
            launch_profile_id=launch_profile_id,
            transport=transport,
        )
        return None
    if _is_legacy_profile_id(connection_id) or _is_legacy_profile_id(harness_id):
        raise ValueError("legacy connection and harness identities must be used together")

    if harness_id in SERVER_OWNED_AGENT_HARNESS_IDS:
        if not connection_id.startswith("pc_"):
            raise ValueError("agent harnesses require a canonical connection public ID")
        if connection_kind not in {
            "api",
            "subscription_runtime",
            "gateway",
            "local_runtime",
        }:
            raise ValueError("agent harnesses require a canonical connection kind")
        if not provider_id or not model_id:
            raise ValueError("agent harnesses require an exact provider and model")
        expected_runtime = agent_harness_runtime(harness_id)
        if (cli_base, launch_profile_id, transport) != expected_runtime:
            raise ValueError("agent harness runtime configuration is server-owned")
        return ResolvedAgentRuntime(
            provider_id=provider_id,
            connection_id=connection_id,
            connection_kind=connection_kind,
            model_id=model_id,
            variant_id=variant_id,
            harness_id=harness_id,
            cli_base=cli_base,
            launch_profile_id=launch_profile_id,
            transport=transport,
        )

    resolved, _provider, _connection, _model, _harness = _resolve_known_agent_runtime(
        provider_id=provider_id,
        connection_id=connection_id,
        model_id=model_id,
        harness_id=harness_id,
    )
    if connection_kind != resolved.connection_kind:
        raise ValueError("connection kind does not match the server capability mapping")
    if (
        cli_base != resolved.cli_base
        or launch_profile_id != resolved.launch_profile_id
        or transport != resolved.transport
    ):
        raise ValueError("runtime configuration does not match the server capability mapping")
    return resolved


__all__ = [
    "CATALOG_VERSION",
    "ResolvedAgentRuntime",
    "composed_agent_capability_catalog",
    "is_legacy_agent_profile",
    "public_agent_capability_catalog",
    "resolve_agent_runtime",
    "validate_persisted_agent_runtime",
]
