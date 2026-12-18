from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    app_name: str = "pdo-api"
    otel_exporter_otlp_endpoint: str = Field(default="", alias="OTEL_EXPORTER_OTLP_ENDPOINT")
    otel_jaeger_ui_url: str = Field(default="", alias="OTEL_JAEGER_UI_URL")
    otel_service_name: str = Field(default="pdo-api", alias="OTEL_SERVICE_NAME")
    otel_traces_exporter: str = Field(default="jsonl", alias="OTEL_TRACES_EXPORTER")
    otel_jsonl_batch_enabled: bool = Field(default=False, alias="PDO_OTEL_JSONL_BATCH_ENABLED")
    logfire_enabled: bool = Field(default=False, alias="LOGFIRE_ENABLED")
    logfire_token: str = Field(default="", alias="LOGFIRE_TOKEN")
    provider_credential_keyring_json: str = Field(
        default="",
        alias="PDO_PROVIDER_CREDENTIAL_KEYRING_JSON",
        repr=False,
    )
    provider_credential_active_key_version: str = Field(
        default="",
        alias="PDO_PROVIDER_CREDENTIAL_ACTIVE_KEY_VERSION",
    )
    provider_catalog_enabled: bool = Field(
        default=False,
        alias="PDO_PROVIDER_CATALOG_ENABLED",
    )
    add_agent_presets: str = Field(default="", alias="PDO_ADD_AGENT_PRESETS")
    provider_api_runtime_enabled: bool = Field(
        default=False,
        alias="PDO_PROVIDER_API_RUNTIME_ENABLED",
    )
    provider_chat_harness_enabled: bool = Field(
        default=False,
        alias="PDO_PROVIDER_CHAT_HARNESS_ENABLED",
    )
    provider_node_executable: str = Field(
        default="",
        alias="PDO_PROVIDER_NODE_EXECUTABLE",
    )
    provider_codex_subscription_enabled: bool = Field(
        default=False,
        alias="PDO_PROVIDER_CODEX_SUBSCRIPTION_ENABLED",
    )
    provider_codex_subscription_executable: str = Field(
        default="",
        alias="PDO_PROVIDER_CODEX_SUBSCRIPTION_EXECUTABLE",
    )
    provider_claude_subscription_enabled: bool = Field(
        default=False,
        alias="PDO_PROVIDER_CLAUDE_SUBSCRIPTION_ENABLED",
    )
    provider_claude_subscription_executable: str = Field(
        default="",
        alias="PDO_PROVIDER_CLAUDE_SUBSCRIPTION_EXECUTABLE",
    )
    provider_gemini_subscription_enabled: bool = Field(
        default=False,
        alias="PDO_PROVIDER_GEMINI_SUBSCRIPTION_ENABLED",
    )
    provider_xai_subscription_enabled: bool = Field(
        default=False,
        alias="PDO_PROVIDER_XAI_SUBSCRIPTION_ENABLED",
    )
    voice_attended_fixture_path: str = Field(
        default="",
        alias="PDO_VOICE_ATTENDED_FIXTURE_PATH",
        repr=False,
    )
    voice_attended_fixture_sha256: str = Field(
        default="",
        alias="PDO_VOICE_ATTENDED_FIXTURE_SHA256",
    )
    voice_attended_transcript_sha256: str = Field(
        default="",
        alias="PDO_VOICE_ATTENDED_TRANSCRIPT_SHA256",
    )
    routine_runtime_wait_seconds: int = Field(
        default=86400,
        alias="PDO_ROUTINE_RUNTIME_WAIT_SECONDS",
    )
    routine_reply_timeout_seconds: int = Field(
        default=3600,
        alias="PDO_ROUTINE_REPLY_TIMEOUT_SECONDS",
    )


def get_settings() -> Settings:
    return Settings()
