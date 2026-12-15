"""The released Add Agent catalog and its request-only binding policy."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from app.agent_execution_options import Binding, NATIVE_BINDING, revision
from app.openagents_add_agent_catalog import MarketplaceMetadata, list_marketplace_entries
from app.provider_connections import ProviderConnection

PresetId = Literal["codex", "claude", "gemini", "deepseek", "grok", "glm", "hermes", "opencode", "openclaw"]
PresetState = Literal["support_pending", "install_required", "connect_account", "choose_model", "detected"]
AuthMode = Literal["native_account", "organization_api", "organization_subscription"]
PILOT_PRESETS = frozenset({"codex", "glm"})
GLM_PILOT_MODEL = "glm-5.3"
GLM_PILOT_VARIANT = "low"


class SetupPresetItem(BaseModel):
    id: str
    title: str
    subtitle: str
    group: Literal["vendor", "choose_provider"]
    lifecycle: Literal["current", "legacy", "retired"] = "current"
    search_aliases: tuple[str, ...] = ()
    provider_ids: tuple[str, ...] = ()
    auth_modes: tuple[AuthMode, ...] = ()
    runtime_label: str
    state: PresetState = "support_pending"
    reason_code: Literal[
        "qualification_pending", "runtime_unavailable", "cli_missing", "account_checked_at_launch",
        "connection_required", "project_attachment_required",
    ] | None = "qualification_pending"
    marketplace: MarketplaceMetadata | None = None


class SetupPresetHost(BaseModel):
    kind: Literal["local_windows"] = "local_windows"
    enrollment: Literal["connected", "unbound", "waiting", "offline", "stale", "unknown"] = "unknown"
    attachment: Literal["attached", "required", "unknown"] = "unknown"


class SetupPresetsResponse(BaseModel):
    version: Literal[1] = 1
    enabled: bool
    revision: str
    can_manage_connections: bool
    host: SetupPresetHost
    items: tuple[SetupPresetItem, ...]


_PRESETS = (
    SetupPresetItem(id="codex", title="Codex", subtitle="OpenAI", group="vendor", runtime_label="Codex CLI"),
    SetupPresetItem(id="claude", title="Claude", subtitle="Anthropic", group="vendor", runtime_label="Claude Code"),
    SetupPresetItem(id="gemini", title="Gemini", subtitle="Google", group="vendor", runtime_label="Antigravity CLI",
                    search_aliases=("Gemini CLI", "agy")),
    SetupPresetItem(id="deepseek", title="DeepSeek", subtitle="DeepSeek", group="vendor", runtime_label="DeepSeek Harness"),
    SetupPresetItem(id="grok", title="Grok", subtitle="xAI", group="vendor", runtime_label="Grok Build CLI",
                    search_aliases=("Cursor", "Cursor CLI")),
    SetupPresetItem(id="glm", title="GLM", subtitle="Z.AI", group="vendor", runtime_label="Model API"),
    SetupPresetItem(id="hermes", title="Hermes Agent", subtitle="Choose a provider", group="choose_provider",
                    runtime_label="Hermes Agent"),
    SetupPresetItem(id="opencode", title="OpenCode", subtitle="Choose a provider", group="choose_provider",
                    runtime_label="OpenCode"),
    SetupPresetItem(id="openclaw", title="OpenClaw", subtitle="Choose a provider", group="choose_provider",
                    runtime_label="OpenClaw"),
)


def enabled_setup_presets(configured: str) -> frozenset[str]:
    return PILOT_PRESETS.intersection(value.strip() for value in configured.split(","))


def is_glm_standard_connection(connection: ProviderConnection | None) -> bool:
    return (
        connection is not None
        and connection.provider_id == "zai"
        and connection.connection_kind == "api"
        and connection.endpoint_profile_id == "zai.official"
        and connection.auth_method_id == "zai.api-key"
        and "llm" in connection.capabilities
    )


def requires_preset_release(binding: Binding) -> bool:
    return binding.provider in {"zai", "zai-coding-plan"} or (
        binding.provider == "xai" and binding.canonical().harness_id == "grok-build"
    )


def matches_preset(preset_id: str, binding: Binding, connection: ProviderConnection | None) -> bool:
    binding = binding.canonical()
    if preset_id == "codex":
        return binding == NATIVE_BINDING
    if preset_id == "glm":
        return (
            binding.provider == "zai"
            and binding.harness_id == "direct"
            and binding.model == GLM_PILOT_MODEL
            and binding.variant_id == GLM_PILOT_VARIANT
            and is_glm_standard_connection(connection)
        )
    return False


def allows_new_binding(
    binding: Binding,
    connection: ProviderConnection | None,
    *,
    enabled: frozenset[str],
    preset_id: str | None,
    purpose: Literal["create", "rebind"],
) -> bool:
    if preset_id is not None:
        return preset_id in enabled and matches_preset(preset_id, binding, connection)
    if not requires_preset_release(binding):
        return True
    return purpose == "rebind" and "glm" in enabled and matches_preset("glm", binding, connection)


# Gemini maps to the approved Antigravity runtime. Grok has its own product card.
_DONOR_ALIASES = {"antigravity": "gemini"}


def _marketplace_presets() -> tuple[SetupPresetItem, ...]:
    donor = list_marketplace_entries()
    visible = {
        _DONOR_ALIASES.get(name, name): metadata
        for name, metadata in donor if name not in {"gemini", "cursor"}
    }
    visible["glm"] = MarketplaceMetadata(
        label="GLM", description="Z.AI Standard model access using a verified organization API key.",
        vendor="Z.AI", homepage="https://z.ai/", tags=("model API", "coding", "z.ai"), order=10,
    )
    visible["grok"] = MarketplaceMetadata(
        label="Grok Build CLI", vendor="xAI",
        description="Grok's unified coding CLI. The PDO integration is pending.",
        homepage="https://x.ai/build",
        tags=("coding", "cli"), featured=True, order=4,
    )
    mapped = [
        preset.model_copy(update={"marketplace": visible.pop(preset.id, None)}) for preset in _PRESETS
    ]
    mapped.extend(
        SetupPresetItem(
            id=name, title=info.label, subtitle=info.vendor, group="choose_provider",
            runtime_label=info.dependencies[0] if info.dependencies else "Built-in",
            marketplace=info,
        )
        for name, info in visible.items()
    )
    return tuple(mapped)


def build_setup_presets(
    configured: frozenset[str], active: frozenset[str], *, can_manage: bool,
    codex_installed: bool, glm_has_connection: bool, host: SetupPresetHost,
) -> SetupPresetsResponse:
    items = []
    for preset in _marketplace_presets() if configured else ():
        item = preset
        if host.attachment == "required" and preset.id in active:
            item = preset.model_copy(update={"reason_code": "project_attachment_required"})
        elif preset.id == "codex" and preset.id in active:
            item = preset.model_copy(update={
                "provider_ids": ("openai",), "auth_modes": ("native_account",),
                "state": "detected" if codex_installed else "install_required",
                "reason_code": "account_checked_at_launch" if codex_installed else "cli_missing",
            })
        elif preset.id == "glm" and preset.id in active:
            item = preset.model_copy(update={
                "provider_ids": ("zai",), "auth_modes": ("organization_api",),
                "state": "choose_model" if glm_has_connection else "connect_account",
                "reason_code": None if glm_has_connection else "connection_required",
            })
        elif preset.id in configured:
            item = preset.model_copy(update={"reason_code": "runtime_unavailable"})
        items.append(item)
    payload = {
        "enabled": bool(configured), "can_manage_connections": can_manage,
        "host": host.model_dump(), "items": [item.model_dump() for item in items],
    }
    return SetupPresetsResponse(revision=revision(payload), **payload)
