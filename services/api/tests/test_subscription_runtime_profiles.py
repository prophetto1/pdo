from __future__ import annotations

import sys

import pytest

from app.settings import Settings
from app.subscription_runtimes import SubscriptionRuntimeRegistry


def test_profiles_are_finite_pinned_and_policy_attributed() -> None:
    registry = SubscriptionRuntimeRegistry(Settings())
    profiles = {item.profile.runtime_profile_id: item.profile for item in registry.list()}

    assert set(profiles) == {
        "openai.codex-v1",
        "anthropic.claude-code-v1",
        "google.gemini-cli-v1",
        "xai.supergrok-v1",
    }
    assert (
        profiles["openai.codex-v1"].package_name,
        profiles["openai.codex-v1"].pinned_version,
    ) == (
        "@openai/codex",
        "0.147.0",
    )
    assert (
        profiles["anthropic.claude-code-v1"].package_name,
        profiles["anthropic.claude-code-v1"].pinned_version,
    ) == ("@anthropic-ai/claude-code", "2.1.232")
    assert profiles["openai.codex-v1"].model_id == "gpt-5.4"
    assert profiles["anthropic.claude-code-v1"].model_id == "claude-sonnet-4-5"
    assert profiles["google.gemini-cli-v1"].model_id is None
    assert profiles["xai.supergrok-v1"].model_id is None
    assert all(profile.policy_reviewed_on == "2026-08-13" for profile in profiles.values())
    assert all(
        source.startswith("https://")
        for profile in profiles.values()
        for source in profile.primary_sources
    )


def test_every_profile_is_default_false_and_executable_configuration_is_server_only(
    tmp_path,
) -> None:
    defaults = SubscriptionRuntimeRegistry(Settings())
    assert all(not item.available for item in defaults.list())

    unconfigured = SubscriptionRuntimeRegistry(
        Settings(PDO_PROVIDER_CODEX_SUBSCRIPTION_ENABLED=True)
    )
    assert unconfigured.availability("openai.codex-v1").reason_code == (
        "provider.subscription_runtime_not_configured"
    )

    configured = SubscriptionRuntimeRegistry(
        Settings(
            PDO_PROVIDER_CODEX_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_CODEX_SUBSCRIPTION_EXECUTABLE=sys.executable,
        )
    )
    assert configured.availability("openai.codex-v1").available is True
    launch = configured.launch("openai.codex-v1")
    assert launch.executable.is_absolute()
    assert str(launch.executable) not in repr(launch)

    relative = SubscriptionRuntimeRegistry(
        Settings(
            PDO_PROVIDER_CODEX_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_CODEX_SUBSCRIPTION_EXECUTABLE="relative/codex",
        )
    )
    assert relative.availability("openai.codex-v1").reason_code == (
        "provider.subscription_runtime_executable_invalid"
    )

    missing = tmp_path / "missing-runtime"
    invalid = SubscriptionRuntimeRegistry(
        Settings(
            PDO_PROVIDER_CLAUDE_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_CLAUDE_SUBSCRIPTION_EXECUTABLE=str(missing.resolve()),
        )
    )
    assert invalid.availability("anthropic.claude-code-v1").reason_code == (
        "provider.subscription_runtime_executable_invalid"
    )


def test_gemini_consumer_subscription_and_supergrok_stay_policy_blocked() -> None:
    registry = SubscriptionRuntimeRegistry(
        Settings(
            PDO_PROVIDER_GEMINI_SUBSCRIPTION_ENABLED=True,
            PDO_PROVIDER_XAI_SUBSCRIPTION_ENABLED=True,
        )
    )
    gemini = registry.availability("google.gemini-cli-v1")
    supergrok = registry.availability("xai.supergrok-v1")
    assert gemini.available is False
    assert gemini.reason_code == "provider.subscription_runtime_consumer_boundary_blocked"
    assert supergrok.available is False
    assert supergrok.reason_code == "provider.subscription_runtime_review_required"
    with pytest.raises(LookupError):
        registry.launch("google.gemini-cli-v1")


def test_unknown_profile_is_not_a_dynamic_runtime_escape() -> None:
    registry = SubscriptionRuntimeRegistry(Settings())
    assert registry.get("browser.supplied-runtime") is None
    with pytest.raises(LookupError):
        registry.availability("browser.supplied-runtime")
