from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from fastapi import HTTPException, Request

from app.platform_voice_config import deepgram_api_key, default_config


VoiceCapability = Literal["stt", "tts"]


@dataclass(frozen=True)
class VoicePolicyGrant:
    surface: str
    capability: VoiceCapability
    config: dict[str, Any]
    provider_key: str

    @property
    def config_revision_id(self) -> str | None:
        value = self.config.get("revision_id")
        return str(value) if value else None


def effective_voice_config(request: Request | None = None) -> dict[str, Any]:
    if request is not None:
        store = getattr(request.app.state, "platform_voice_config_store", None)
        if store is not None:
            return store.get_effective_config()
    config = default_config()
    config["revision_id"] = None
    return config


def require_voice_capability(
    request: Request,
    surface: str,
    capability: VoiceCapability,
) -> VoicePolicyGrant:
    config = effective_voice_config(request)
    mode = str(config.get("mode") or "disabled")
    enabled_surfaces = set(config.get("enabled_surfaces") or [])

    if surface != "pdo.chat":
        _disabled()
    if mode == "disabled" or surface not in enabled_surfaces:
        _disabled()
    if mode != "stt" or capability != "stt":
        _disabled()

    key = deepgram_api_key()
    if not key:
        raise HTTPException(status_code=503, detail="voice provider key is not configured")
    return VoicePolicyGrant(surface=surface, capability=capability, config=config, provider_key=key)


def voice_capability_status(
    request: Request,
    surface: str,
    capability: VoiceCapability,
) -> dict[str, Any]:
    config = effective_voice_config(request)
    provider_key_configured = bool(deepgram_api_key())
    return _voice_capability_status(config, surface, capability, provider_key_configured)


def voice_runtime_status(request: Request, surface: str = "pdo.chat") -> dict[str, Any]:
    config = effective_voice_config(request)
    provider_key_configured = bool(deepgram_api_key())
    return {
        "surface": surface,
        "mode": config.get("mode") or "disabled",
        "enabled_surfaces": config.get("enabled_surfaces", []),
        "provider": config.get("provider", {"id": "deepgram", "label": "Deepgram", "capabilities": []}),
        "provider_key_configured": provider_key_configured,
        "config_revision_id": config.get("revision_id"),
        "capabilities": {
            "stt": _voice_capability_status(config, surface, "stt", provider_key_configured),
            "tts": _voice_capability_status(config, surface, "tts", provider_key_configured),
        },
        "stt": config.get("stt", {}),
        "tts": config.get("tts", {}),
        "agent": config.get("agent", {}),
    }


def _voice_capability_status(
    config: dict[str, Any],
    surface: str,
    capability: VoiceCapability,
    provider_key_configured: bool,
) -> dict[str, Any]:
    mode = str(config.get("mode") or "disabled")
    enabled_surfaces = set(config.get("enabled_surfaces") or [])
    if surface != "pdo.chat":
        return {"available": False, "reason": "voice surface is disabled"}
    if mode == "disabled" or surface not in enabled_surfaces:
        return {"available": False, "reason": "voice surface is disabled"}
    if mode != "stt" or capability != "stt":
        return {"available": False, "reason": "voice surface is disabled"}
    if not provider_key_configured:
        return {"available": False, "reason": "voice provider key is not configured"}
    return {"available": True, "reason": None}


def _disabled() -> None:
    raise HTTPException(status_code=403, detail="voice surface is disabled")
