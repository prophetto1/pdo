"""Finite provider-owned subscription runtime profiles and launch custody.

The public profile contains safe catalog facts only.  The executable mapping is
resolved exclusively from server settings and never enters API responses,
provider connection rows, action events, or browser-editable state.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.settings import Settings


@dataclass(frozen=True, slots=True)
class SubscriptionRuntimeProfile:
    runtime_profile_id: str
    provider_id: str
    model_id: str | None
    auth_method_id: str
    adapter_id: str
    runtime_revision: str
    feature_flag: str
    attended_login: bool
    streaming: bool
    cancellation: bool
    session_affinity: bool
    package_name: str | None
    pinned_version: str | None
    protocol: str | None
    executable_setting: str | None
    policy_status: str
    policy_reviewed_on: str
    primary_sources: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SubscriptionRuntimeAvailability:
    profile: SubscriptionRuntimeProfile
    available: bool
    reason_code: str | None


@dataclass(frozen=True, slots=True, repr=False)
class SubscriptionRuntimeLaunch:
    profile: SubscriptionRuntimeProfile
    executable: Path

    def __repr__(self) -> str:
        return (
            "<SubscriptionRuntimeLaunch "
            f"runtime_profile_id={self.profile.runtime_profile_id!r} executable=redacted>"
        )


_PROFILES = (
    SubscriptionRuntimeProfile(
        runtime_profile_id="openai.codex-v1",
        provider_id="openai",
        model_id="gpt-5.4",
        auth_method_id="openai.codex-subscription",
        adapter_id="openai.codex-subscription",
        runtime_revision="pdo.subscription-profile.v1",
        feature_flag="provider_codex_subscription_enabled",
        attended_login=True,
        streaming=True,
        cancellation=True,
        session_affinity=True,
        package_name="@openai/codex",
        pinned_version="0.147.0",
        protocol="codex.app-server.v2",
        executable_setting="provider_codex_subscription_executable",
        policy_status="approved_official_runtime",
        policy_reviewed_on="2026-08-13",
        primary_sources=(
            "https://developers.openai.com/codex/app-server/",
            "https://help.openai.com/en/articles/9039756",
        ),
    ),
    SubscriptionRuntimeProfile(
        runtime_profile_id="anthropic.claude-code-v1",
        provider_id="anthropic",
        model_id="claude-sonnet-4-5",
        auth_method_id="anthropic.claude-code-subscription",
        adapter_id="anthropic.claude-code-subscription",
        runtime_revision="pdo.subscription-profile.v1",
        feature_flag="provider_claude_subscription_enabled",
        attended_login=True,
        streaming=True,
        cancellation=True,
        session_affinity=True,
        package_name="@anthropic-ai/claude-code",
        pinned_version="2.1.232",
        protocol="claude.stream-json.v1",
        executable_setting="provider_claude_subscription_executable",
        policy_status="approved_official_runtime",
        policy_reviewed_on="2026-08-13",
        primary_sources=(
            "https://docs.anthropic.com/en/docs/claude-code/getting-started",
            "https://docs.anthropic.com/en/docs/claude-code/cli-usage",
        ),
    ),
    SubscriptionRuntimeProfile(
        runtime_profile_id="google.gemini-cli-v1",
        provider_id="google",
        model_id=None,
        auth_method_id="google.gemini-cli-subscription",
        adapter_id="google.gemini-cli-subscription",
        runtime_revision="pdo.subscription-profile.v1",
        feature_flag="provider_gemini_subscription_enabled",
        attended_login=True,
        streaming=True,
        cancellation=True,
        session_affinity=True,
        package_name="@google/gemini-cli",
        pinned_version="0.51.0",
        protocol=None,
        executable_setting=None,
        policy_status="blocked_consumer_subscription_boundary",
        policy_reviewed_on="2026-08-13",
        primary_sources=(
            "https://github.com/google-gemini/gemini-cli/blob/main/docs/resources/tos-privacy.md",
            "https://github.com/google-gemini/gemini-cli/discussions/28017",
        ),
    ),
    SubscriptionRuntimeProfile(
        runtime_profile_id="xai.supergrok-v1",
        provider_id="xai",
        model_id=None,
        auth_method_id="xai.supergrok-subscription",
        adapter_id="xai.supergrok-subscription",
        runtime_revision="pdo.subscription-profile.v1",
        feature_flag="provider_xai_subscription_enabled",
        attended_login=True,
        streaming=False,
        cancellation=False,
        session_affinity=False,
        package_name=None,
        pinned_version=None,
        protocol=None,
        executable_setting=None,
        policy_status="blocked_no_reviewed_runtime",
        policy_reviewed_on="2026-08-13",
        primary_sources=("https://docs.x.ai/grok/overview",),
    ),
)


class SubscriptionRuntimeRegistry:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._profiles = {profile.runtime_profile_id: profile for profile in _PROFILES}

    def list(self) -> tuple[SubscriptionRuntimeAvailability, ...]:
        return tuple(self.availability(profile_id) for profile_id in sorted(self._profiles))

    def get(self, runtime_profile_id: str) -> SubscriptionRuntimeProfile | None:
        return self._profiles.get(runtime_profile_id)

    def availability(self, runtime_profile_id: str) -> SubscriptionRuntimeAvailability:
        profile = self._profiles.get(runtime_profile_id)
        if profile is None:
            raise LookupError("subscription runtime profile is unavailable")
        enabled = bool(getattr(self._settings, profile.feature_flag))
        if not enabled:
            return SubscriptionRuntimeAvailability(
                profile=profile,
                available=False,
                reason_code="provider.subscription_runtime_disabled",
            )
        if profile.policy_status != "approved_official_runtime":
            return SubscriptionRuntimeAvailability(
                profile=profile,
                available=False,
                reason_code=(
                    "provider.subscription_runtime_consumer_boundary_blocked"
                    if profile.runtime_profile_id == "google.gemini-cli-v1"
                    else "provider.subscription_runtime_review_required"
                ),
            )
        executable_value = (
            str(getattr(self._settings, profile.executable_setting) or "").strip()
            if profile.executable_setting
            else ""
        )
        if not executable_value:
            return SubscriptionRuntimeAvailability(
                profile=profile,
                available=False,
                reason_code="provider.subscription_runtime_not_configured",
            )
        executable = Path(executable_value)
        if not executable.is_absolute() or not executable.is_file():
            return SubscriptionRuntimeAvailability(
                profile=profile,
                available=False,
                reason_code="provider.subscription_runtime_executable_invalid",
            )
        return SubscriptionRuntimeAvailability(profile=profile, available=True, reason_code=None)

    def launch(self, runtime_profile_id: str) -> SubscriptionRuntimeLaunch:
        availability = self.availability(runtime_profile_id)
        if not availability.available:
            raise LookupError(
                availability.reason_code or "provider.subscription_runtime_unavailable"
            )
        setting_name = availability.profile.executable_setting
        assert setting_name is not None
        executable = Path(str(getattr(self._settings, setting_name))).resolve(strict=True)
        if not executable.is_file():
            raise LookupError("provider.subscription_runtime_executable_invalid")
        return SubscriptionRuntimeLaunch(availability.profile, executable)
