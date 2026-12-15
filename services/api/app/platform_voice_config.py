from __future__ import annotations

import copy
import os
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


SCHEMA_VERSION = "voice-config.v1"
CONFIG_KEY = "platform-default"
DEEPGRAM_API_KEY_ENV = "PDO_DEEPGRAM_API_KEY"

ALLOWED_MODES = {"disabled", "stt"}
ALLOWED_SURFACES = {"pdo.chat"}
ALLOWED_STT_MODELS = {"nova-3", "nova-3-general", "nova-2"}
ALLOWED_TTS_MODELS = {
    "aura-2-thalia-en",
    "aura-2-asteria-en",
    "aura-2-luna-en",
    "aura-2-stella-en",
}
ALLOWED_PLAYBACK_POLICIES = {"manual", "automatic", "off"}
ALLOWED_MIME_TYPES = [
    "audio/webm",
    "audio/webm;codecs=opus",
    "audio/mp4",
    "audio/mpeg",
    "audio/wav",
]


class PlatformVoiceConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["disabled", "stt"] | None = None
    enabled_surfaces: list[str] | None = None
    stt: dict[str, Any] | None = None
    tts: dict[str, Any] | None = None
    agent: dict[str, Any] | None = None


def deepgram_api_key() -> str:
    return (os.environ.get(DEEPGRAM_API_KEY_ENV) or "").strip()


def provider_key_configured() -> bool:
    return bool(deepgram_api_key())


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def default_config() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "disabled",
        "enabled_surfaces": [],
        "provider": {
            "id": "deepgram",
            "label": "Deepgram",
            "capabilities": ["stt"],
        },
        "stt": {
            "model": "nova-3",
            "language": None,
            "smart_format": True,
            "keyterms": [],
            "prompt": "",
            "max_audio_base64_chars": 20_000_000,
            "max_audio_bytes": 10_000_000,
            "max_recording_seconds": 30,
            "allowed_mime_types": ALLOWED_MIME_TYPES,
        },
        "tts": {
            "model": "aura-2-thalia-en",
            "output_format": "audio/mpeg",
            "max_text_chars": 5000,
        },
        "agent": {
            "thinking_model": "gpt-4o-mini",
            "playback_policy": "manual",
            "spoken_responses_default": False,
            "greeting_enabled": False,
            "greeting": "",
            "system_prompt": "Agent voice playback is deferred for the PDO chat STT slice.",
        },
    }


def config_options() -> dict[str, Any]:
    return {
        "modes": ["disabled", "stt"],
        "surfaces": [{"id": "pdo.chat", "label": "PDO chat"}],
        "providers": [
            {
                "id": "deepgram",
                "label": "Deepgram",
                "capabilities": ["stt"],
            }
        ],
        "stt_models": sorted(ALLOWED_STT_MODELS),
        "tts_models": sorted(ALLOWED_TTS_MODELS),
        "playback_policies": ["manual", "automatic", "off"],
        "allowed_mime_types": ALLOWED_MIME_TYPES,
    }


def validate_update(
    update: PlatformVoiceConfigUpdate,
    *,
    current_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    config = normalize_config(current_config or default_config())
    payload = update.model_dump(exclude_unset=True)

    if "mode" in payload:
        config["mode"] = payload["mode"]
    if "enabled_surfaces" in payload:
        surfaces = payload["enabled_surfaces"] or []
        unsupported = sorted(set(surfaces) - ALLOWED_SURFACES)
        if unsupported:
            raise ValueError(f"unsupported voice surface: {', '.join(unsupported)}")
        config["enabled_surfaces"] = surfaces
    if "stt" in payload and payload["stt"] is not None:
        config["stt"] = _merge_stt(config["stt"], payload["stt"])
    if "tts" in payload and payload["tts"] is not None:
        config["tts"] = _merge_tts(config["tts"], payload["tts"])
    if "agent" in payload and payload["agent"] is not None:
        config["agent"] = _merge_agent(config["agent"], payload["agent"])

    config["schema_version"] = SCHEMA_VERSION
    config["provider"] = default_config()["provider"]
    config["stt"]["allowed_mime_types"] = ALLOWED_MIME_TYPES
    config["tts"]["output_format"] = "audio/mpeg"
    return config


def response_from_record(
    *,
    config: dict[str, Any],
    source: Literal["default", "revision"],
    revision_id: str | None,
    updated_at: str | None,
    updated_by_user_id: str | None,
) -> dict[str, Any]:
    body = normalize_config(config)
    body["scope"] = "platform-operator"
    body["source"] = source
    body["provider_key_configured"] = provider_key_configured()
    body["updated_at"] = updated_at
    body["updated_by_user_id"] = updated_by_user_id
    body["revision_id"] = revision_id
    body["options"] = config_options()
    return body


def normalize_config(config: dict[str, Any]) -> dict[str, Any]:
    body = copy.deepcopy(default_config())
    incoming = copy.deepcopy(config or {})

    for key in ("schema_version", "mode", "enabled_surfaces"):
        if key in incoming:
            body[key] = incoming[key]
    for key in ("stt", "tts", "agent"):
        if isinstance(incoming.get(key), dict):
            body[key].update(incoming[key])

    body["schema_version"] = SCHEMA_VERSION
    if body.get("mode") not in ALLOWED_MODES:
        body["mode"] = "stt"
    body["enabled_surfaces"] = [
        surface for surface in body.get("enabled_surfaces", []) if surface in ALLOWED_SURFACES
    ]
    body["provider"] = default_config()["provider"]
    body["stt"]["allowed_mime_types"] = ALLOWED_MIME_TYPES
    body["tts"]["output_format"] = "audio/mpeg"
    return body


def _merge_stt(current: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    result = {**current}
    allowed = {
        "model",
        "language",
        "smart_format",
        "keyterms",
        "prompt",
        "max_audio_base64_chars",
        "max_audio_bytes",
        "max_recording_seconds",
    }
    unknown = sorted(set(incoming) - allowed)
    if unknown:
        raise ValueError(f"unsupported stt fields: {', '.join(unknown)}")
    if "model" in incoming:
        if incoming["model"] not in ALLOWED_STT_MODELS:
            raise ValueError("unsupported stt model")
        result["model"] = incoming["model"]
    if "language" in incoming:
        language = incoming["language"]
        if language is not None and (not isinstance(language, str) or len(language) > 32):
            raise ValueError("invalid stt language")
        result["language"] = language
    if "smart_format" in incoming:
        result["smart_format"] = bool(incoming["smart_format"])
    if "keyterms" in incoming:
        keyterms = incoming["keyterms"] or []
        if len(keyterms) > 50 or any(not isinstance(term, str) or not 1 <= len(term) <= 80 for term in keyterms):
            raise ValueError("invalid stt keyterms")
        result["keyterms"] = keyterms
    if "prompt" in incoming:
        prompt = str(incoming["prompt"] or "")
        if len(prompt) > 2000:
            raise ValueError("stt prompt is too long")
        result["prompt"] = prompt
    if "max_audio_base64_chars" in incoming:
        result["max_audio_base64_chars"] = _bounded_int(incoming["max_audio_base64_chars"], 1_000_000, 20_000_000)
    if "max_audio_bytes" in incoming:
        result["max_audio_bytes"] = _bounded_int(incoming["max_audio_bytes"], 500_000, 10_000_000)
    if "max_recording_seconds" in incoming:
        result["max_recording_seconds"] = _bounded_int(incoming["max_recording_seconds"], 5, 60)
    return result


def _merge_tts(current: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    result = {**current}
    allowed = {"model", "max_text_chars"}
    unknown = sorted(set(incoming) - allowed)
    if unknown:
        raise ValueError(f"unsupported tts fields: {', '.join(unknown)}")
    if "model" in incoming:
        if incoming["model"] not in ALLOWED_TTS_MODELS:
            raise ValueError("unsupported tts model")
        result["model"] = incoming["model"]
    if "max_text_chars" in incoming:
        result["max_text_chars"] = _bounded_int(incoming["max_text_chars"], 200, 5000)
    return result


def _merge_agent(current: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    result = {**current}
    allowed = {
        "thinking_model",
        "playback_policy",
        "spoken_responses_default",
        "greeting_enabled",
        "greeting",
        "system_prompt",
    }
    unknown = sorted(set(incoming) - allowed)
    if unknown:
        raise ValueError(f"unsupported agent fields: {', '.join(unknown)}")
    if "thinking_model" in incoming:
        result["thinking_model"] = str(incoming["thinking_model"] or "gpt-4o-mini")
    if "playback_policy" in incoming:
        if incoming["playback_policy"] not in ALLOWED_PLAYBACK_POLICIES:
            raise ValueError("unsupported playback policy")
        result["playback_policy"] = incoming["playback_policy"]
    if "spoken_responses_default" in incoming:
        result["spoken_responses_default"] = bool(incoming["spoken_responses_default"])
    if "greeting_enabled" in incoming:
        result["greeting_enabled"] = bool(incoming["greeting_enabled"])
    if "greeting" in incoming:
        greeting = str(incoming["greeting"] or "")
        if len(greeting) > 500:
            raise ValueError("agent greeting is too long")
        result["greeting"] = greeting
    if "system_prompt" in incoming:
        prompt = str(incoming["system_prompt"] or "")
        if len(prompt) > 4000:
            raise ValueError("agent system prompt is too long")
        result["system_prompt"] = prompt
    return result


def _bounded_int(value: Any, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"value must be between {minimum} and {maximum}") from exc
    if parsed < minimum or parsed > maximum:
        raise ValueError(f"value must be between {minimum} and {maximum}")
    return parsed
