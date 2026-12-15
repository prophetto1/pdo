from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import voice_policy
from app.platform_voice_config import default_config


class FakeVoiceConfigStore:
    def __init__(self, config: dict):
        self.config = config

    def get_effective_config(self) -> dict:
        return self.config


def fake_request(config: dict):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(platform_voice_config_store=FakeVoiceConfigStore(config))
        )
    )


def config_with(*, mode: str, surfaces: list[str] | None = None) -> dict:
    config = default_config()
    config["mode"] = mode
    config["enabled_surfaces"] = surfaces if surfaces is not None else ["pdo.chat"]
    config["revision_id"] = "revision-test"
    return config


def test_default_voice_config_starts_disabled() -> None:
    config = default_config()
    assert config["mode"] == "disabled"
    assert config["enabled_surfaces"] == []


def test_disabled_blocks_transcribe_before_key_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")

    with pytest.raises(HTTPException) as exc:
        voice_policy.require_voice_capability(fake_request(config_with(mode="disabled")), "pdo.chat", "stt")

    assert exc.value.status_code == 403
    assert exc.value.detail == "voice surface is disabled"


def test_stt_allows_transcribe_but_blocks_tts(monkeypatch: pytest.MonkeyPatch) -> None:
    request = fake_request(config_with(mode="stt"))
    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")

    grant = voice_policy.require_voice_capability(request, "pdo.chat", "stt")
    assert grant.provider_key == "dg-key"
    assert grant.config_revision_id == "revision-test"

    with pytest.raises(HTTPException) as exc:
        voice_policy.require_voice_capability(request, "pdo.chat", "tts")

    assert exc.value.status_code == 403


def test_agent_mode_is_not_active_in_stt_first_slice(monkeypatch: pytest.MonkeyPatch) -> None:
    request = fake_request(config_with(mode="agent"))
    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")

    for capability in ("stt", "tts"):
        with pytest.raises(HTTPException) as exc:
            voice_policy.require_voice_capability(request, "pdo.chat", capability)  # type: ignore[arg-type]
        assert exc.value.status_code == 403


def test_disabled_surface_blocks_even_when_mode_allows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")

    with pytest.raises(HTTPException) as exc:
        voice_policy.require_voice_capability(fake_request(config_with(mode="stt", surfaces=[])), "pdo.chat", "stt")

    assert exc.value.status_code == 403


def test_missing_key_returns_503_after_mode_allows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PDO_DEEPGRAM_API_KEY", raising=False)

    with pytest.raises(HTTPException) as exc:
        voice_policy.require_voice_capability(fake_request(config_with(mode="stt")), "pdo.chat", "stt")

    assert exc.value.status_code == 503
    assert exc.value.detail == "voice provider key is not configured"


def test_voice_runtime_status_reports_disabled_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")
    status = voice_policy.voice_runtime_status(fake_request(default_config()))

    assert status["mode"] == "disabled"
    assert "allow_browser_web_speech_fallback" not in status
    assert status["capabilities"]["stt"] == {
        "available": False,
        "reason": "voice surface is disabled",
    }


def test_voice_runtime_status_reports_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PDO_DEEPGRAM_API_KEY", raising=False)
    status = voice_policy.voice_runtime_status(fake_request(config_with(mode="stt")))

    assert status["capabilities"]["stt"] == {
        "available": False,
        "reason": "voice provider key is not configured",
    }
    assert status["capabilities"]["tts"] == {
        "available": False,
        "reason": "voice surface is disabled",
    }
