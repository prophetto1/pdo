"""Hosted configuration choices. A selection grants no credentials or execution rights."""

from __future__ import annotations

from functools import lru_cache
import json
from typing import Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.openagents_add_agent_catalog import list_marketplace_entries


class CatalogConflict(Exception):
    """The offer, choice or last accepted operation changed."""


class CatalogDenied(Exception):
    """Membership changed while the request was in flight."""


class CatalogInvalidModel(Exception):
    """The model is unavailable in the selected provider's catalog."""


class CatalogStorageUnavailable(Exception):
    """Cloud setup content could not be saved and verified."""


class CatalogChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool
    expected_version: StrictInt = Field(ge=0, le=2147483646)
    operation_id: UUID


class ProjectCatalogChange(CatalogChange):
    offer_version: StrictInt = Field(gt=0, le=2147483647)


class RuntimeSetupDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_id: str | None = Field(max_length=512)


class RuntimeSetupSave(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: UUID
    expected_offer_version: StrictInt = Field(ge=0, le=2147483646)
    configuration: RuntimeSetupDraft


class ProjectRuntimeSetupSave(RuntimeSetupSave):
    expected_selection_version: StrictInt = Field(ge=0, le=2147483646)
    configuration: RuntimeSetupDraft | None


class RuntimeSetup(RuntimeSetupDraft):
    id: UUID


def runtime_setup_id(organization_id: UUID, harness_id: str, provider: str, model_id: str | None) -> UUID:
    return uuid5(organization_id, json.dumps([harness_id, provider, model_id]))


class HarnessOption(BaseModel, frozen=True):
    harness_id: str
    title: str
    icon: str
    description: str
    provider_key: str
    provider_label: str


class CatalogItem(HarnessOption):
    enabled: bool
    version: int
    offer_version: int
    setup: RuntimeSetup | None = None


class HarnessCatalog(BaseModel):
    scope: Literal["organization", "project"]
    can_manage: bool
    items: list[CatalogItem]


# Internal AC profile IDs are distinct from the OpenAgents registry slugs.
# A default is a deferred choice. Never use it as a model_providers ID.
_PROVIDERS = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "google": "Google",
    "xai": "xAI",
    "github-copilot": "GitHub Copilot",
    "alibaba": "Alibaba",
    "harness-default": "Harness default",
}
_PROFILES = (
    ("codex", "codex", "Codex", "openai", ("openai",)),
    ("claude-code", "claude", "Claude Code", "anthropic", ("anthropic",)),
    ("gemini", "gemini", "Gemini CLI", "google", ("google",)),
    ("hermes", "hermes", "Hermes", None, ("harness-default", "openai")),
    ("opencode", "opencode", "OpenCode", None, ("harness-default", "openai", "anthropic")),
    ("copilot", "copilot", "GitHub Copilot CLI", None, ("github-copilot",)),
    ("cursor", "cursor", "Cursor CLI", None, ("harness-default",)),
    ("grok-build", None, "Grok Build", "xai", ("xai",)),
    ("qwen", "qwen-code", "Qwen Code", None, ("harness-default", "alibaba")),
)


@lru_cache(maxsize=1)
def catalog_options() -> tuple[HarnessOption, ...]:
    """Reuse the pinned OpenAgents public registry, excluding machine checks."""
    registry = dict(list_marketplace_entries())
    options = []
    for profile, slug, title, brand, providers in _PROFILES:
        metadata = registry[slug] if slug else None
        if metadata is None:
            description, icon = "xAI’s coding agent for the terminal", "xai"
        else:
            description, icon = metadata.description, metadata.icon
        if profile == "gemini":
            description = "Google’s terminal agent for Gemini models"
        if profile == "copilot":
            description = "GitHub’s coding agent for the terminal"
        for key in providers:
            options.append(HarnessOption(
                harness_id=profile, title=title, icon=brand or icon,
                description=description, provider_key=key, provider_label=_PROVIDERS[key],
            ))
    return tuple(options)


def find_option(harness_id: str, provider_key: str) -> HarnessOption | None:
    return next((item for item in catalog_options()
                 if item.harness_id == harness_id and item.provider_key == provider_key), None)
