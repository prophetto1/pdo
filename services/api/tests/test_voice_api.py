from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.platform_voice_config import default_config
from app.routes import voice as voice_routes


class FakeVoiceConfigStore:
    def __init__(self, config: dict):
        self.config = config

    def get_effective_config(self) -> dict:
        return self.config


class FakeIdentityStore:
    organization_id = "organization-test"
    organization_public_id = "voice"
    project_id = "project-test"
    project_public_id = "voice-project"
    session_hash = "voice-session"
    chat_session_id = "chat-session-test"

    def get_organization_by_public_id(self, organization_public_id: str):
        if organization_public_id == self.organization_public_id:
            return {"id": self.organization_id, "public_id": self.organization_public_id, "status": "active"}
        return None

    def get_membership(self, *, organization_id: str, user_id: str):
        if organization_id == self.organization_id and user_id == "user-test":
            return {"role": "owner", "status": "active"}
        return None

    def get_project_by_public_id(self, *, organization_id: str, project_public_id: str):
        if (
            organization_id == self.organization_id
            and project_public_id == self.project_public_id
        ):
            return {
                "id": self.project_id,
                "organization_id": self.organization_id,
                "project_public_id": self.project_public_id,
                "status": "active",
            }
        return None

    def get_project_membership(
        self, *, organization_id: str, project_id: str, user_id: str
    ):
        if (
            organization_id == self.organization_id
            and project_id == self.project_id
            and user_id == "user-test"
        ):
            return {"role": "owner", "status": "active"}
        return None

    def get_chat_session_by_hash(self, *, organization_id: str, session_hash: str):
        if organization_id == self.organization_id and session_hash == self.session_hash:
            return {
                "id": self.chat_session_id,
                "project_id": self.project_id,
                "session_hash": self.session_hash,
                "status": "active",
            }
        return None


def fake_request(config: dict):
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                identity_store=FakeIdentityStore(),
                platform_voice_config_store=FakeVoiceConfigStore(config),
            )
        )
    )


def stt_config() -> dict:
    config = default_config()
    config["mode"] = "stt"
    config["enabled_surfaces"] = ["pdo.chat"]
    config["revision_id"] = "revision-test"
    config["stt"]["model"] = "nova-2"
    config["stt"]["keyterms"] = ["PDO"]
    config["tts"]["model"] = "aura-2-thalia-en"
    return config


def transcribe_payload(**overrides) -> voice_routes.VoiceTranscribeRequest:
    data = {
        "organization_public_id": FakeIdentityStore.organization_public_id,
        "project_public_id": FakeIdentityStore.project_public_id,
        "session_hash": FakeIdentityStore.session_hash,
        "audio_base64": "ZmFrZS1hdWRpbw==",
        "mime_type": "audio/webm",
        "model": "nova-3",
        "smart_format": True,
        "keyterms": [],
    }
    data.update(overrides)
    return voice_routes.VoiceTranscribeRequest(**data)


def speak_payload(**overrides) -> voice_routes.VoiceSpeakRequest:
    data = {
        "organization_public_id": FakeIdentityStore.organization_public_id,
        "project_public_id": FakeIdentityStore.project_public_id,
        "session_hash": FakeIdentityStore.session_hash,
        "text": "Hello there",
        "model": "aura-2-luna-en",
        "message_id": "message-test",
        "idempotency_key": "voice-message-test",
    }
    data.update(overrides)
    return voice_routes.VoiceSpeakRequest(**data)


def test_transcribe_returns_primary_transcript(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}

    def fake_transcribe(api_key: str, payload: voice_routes.VoiceTranscribeRequest, audio: bytes) -> dict:
        seen["api_key"] = api_key
        seen["model"] = payload.model
        seen["keyterms"] = payload.keyterms
        seen["audio"] = audio
        return {
            "metadata": {"duration": 1.25, "request_id": "dg-request"},
            "results": {
                "channels": [
                    {"alternatives": [{"transcript": "hello PDO", "confidence": 0.94}]},
                ]
            },
        }

    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")
    monkeypatch.setattr(voice_routes, "request_deepgram_transcription", fake_transcribe)

    result = asyncio.run(
        voice_routes.transcribe_voice_sample(
            transcribe_payload(),
            fake_request(stt_config()),
            session={"user_id": "user-test"},
        )
    )

    assert seen == {
        "api_key": "dg-key",
        "model": "nova-2",
        "keyterms": ["PDO"],
        "audio": b"fake-audio",
    }
    assert result["transcript"] == "hello PDO"
    assert result["confidence"] == 0.94
    assert result["duration"] == 1.25
    assert result["request_id"] == "dg-request"
    assert result["provider"] == "deepgram"
    assert result["model"] == "nova-2"
    assert result["config_revision_id"] == "revision-test"


def test_speak_is_policy_disabled_before_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    provider_called = False

    def fake_speech(api_key: str, payload: voice_routes.VoiceSpeakRequest) -> tuple[bytes, str]:
        nonlocal provider_called
        provider_called = True
        return b"mp3-bytes", "audio/mpeg"

    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")
    monkeypatch.setattr(voice_routes, "request_deepgram_speech", fake_speech)

    with pytest.raises(HTTPException) as denied:
        asyncio.run(
            voice_routes.synthesize_voice_sample(
                speak_payload(),
                fake_request(stt_config()),
                session={"user_id": "user-test"},
            )
        )

    assert provider_called is False
    assert denied.value.status_code == 403


def test_transcribe_accepts_browser_webm_codec_mime_before_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict = {}

    def fake_transcribe(api_key: str, payload: voice_routes.VoiceTranscribeRequest, audio: bytes) -> dict:
        seen["mime_type"] = payload.mime_type
        seen["audio"] = audio
        return {
            "metadata": {"request_id": "dg-request"},
            "results": {"channels": [{"alternatives": [{"transcript": "hello PDO"}]}]},
        }

    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")
    monkeypatch.setattr(voice_routes, "request_deepgram_transcription", fake_transcribe)

    result = asyncio.run(
        voice_routes.transcribe_voice_sample(
            transcribe_payload(mime_type="audio/webm;codecs=opus"),
            fake_request(stt_config()),
            session={"user_id": "user-test"},
        )
    )

    assert seen == {"mime_type": "audio/webm;codecs=opus", "audio": b"fake-audio"}
    assert result["transcript"] == "hello PDO"


def test_transcribe_requires_organization_project_session_fields_before_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider_called = False

    def fake_transcribe(*_args, **_kwargs):  # noqa: ANN002, ANN003
        nonlocal provider_called
        provider_called = True
        return {}

    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")
    monkeypatch.setattr(voice_routes, "request_deepgram_transcription", fake_transcribe)

    with pytest.raises(HTTPException) as denied:
        asyncio.run(
            voice_routes.transcribe_voice_sample(
                transcribe_payload(organization_public_id="", session_hash=""),
                fake_request(stt_config()),
                session={"user_id": "user-test"},
            )
        )

    assert denied.value.status_code == 400
    assert provider_called is False


def test_transcribe_rejects_mismatched_organization_project_session_before_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider_called = False

    def fake_transcribe(*_args, **_kwargs):  # noqa: ANN002, ANN003
        nonlocal provider_called
        provider_called = True
        return {}

    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")
    monkeypatch.setattr(voice_routes, "request_deepgram_transcription", fake_transcribe)

    with pytest.raises(HTTPException) as denied:
        asyncio.run(
            voice_routes.transcribe_voice_sample(
                transcribe_payload(session_hash="wrong-session"),
                fake_request(stt_config()),
                session={"user_id": "user-test"},
            )
        )

    assert denied.value.status_code == 404
    assert denied.value.detail == "not found"
    assert provider_called is False


def test_transcribe_rejects_invalid_base64_before_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    provider_called = False

    def fake_transcribe(*_args, **_kwargs):  # noqa: ANN002, ANN003
        nonlocal provider_called
        provider_called = True
        return {}

    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")
    monkeypatch.setattr(voice_routes, "request_deepgram_transcription", fake_transcribe)

    with pytest.raises(HTTPException) as denied:
        asyncio.run(
            voice_routes.transcribe_voice_sample(
                transcribe_payload(audio_base64="not-base64"),
                fake_request(stt_config()),
                session={"user_id": "user-test"},
            )
        )

    assert denied.value.status_code == 400
    assert provider_called is False


def test_transcribe_only_sends_keyterms_for_supported_models(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_urls: list[str] = []

    class FakeDeepgramResponse(io.BytesIO):
        def __enter__(self) -> "FakeDeepgramResponse":
            return self

        def __exit__(self, *_exc_info: object) -> None:
            self.close()

    def fake_urlopen(request, timeout: int):  # noqa: ANN001
        seen_urls.append(request.full_url)
        return FakeDeepgramResponse(
            b'{"metadata": {}, "results": {"channels": [{"alternatives": [{"transcript": "ok"}]}]}}'
        )

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    voice_routes.request_deepgram_transcription(
        "dg-key",
        transcribe_payload(model="nova-3", keyterms=["pdo"]),
        b"fake",
    )
    voice_routes.request_deepgram_transcription(
        "dg-key",
        transcribe_payload(model="nova-2", keyterms=["pdo"]),
        b"fake",
    )

    assert "keyterm=pdo" in seen_urls[0]
    assert "keyterm=pdo" not in seen_urls[1]


def test_transcribe_provider_timeout_returns_504(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request

    def fake_urlopen(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(HTTPException) as failed:
        voice_routes.request_deepgram_transcription("dg-key", transcribe_payload(), b"fake")

    assert failed.value.status_code == 504


def test_speak_rejects_mismatched_organization_project_session_before_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider_called = False

    def fake_speech(*_args, **_kwargs):  # noqa: ANN002, ANN003
        nonlocal provider_called
        provider_called = True
        return b"", "audio/mpeg"

    monkeypatch.setenv("PDO_DEEPGRAM_API_KEY", "dg-key")
    monkeypatch.setattr(voice_routes, "request_deepgram_speech", fake_speech)

    with pytest.raises(HTTPException) as denied:
        asyncio.run(
            voice_routes.synthesize_voice_sample(
                speak_payload(organization_public_id="wrong-workspace"),
                fake_request(stt_config()),
                session={"user_id": "user-test"},
            )
        )

    assert denied.value.status_code == 404
    assert denied.value.detail == "not found"
    assert provider_called is False


def test_speak_provider_timeout_returns_504(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request

    def fake_urlopen(*_args, **_kwargs):  # noqa: ANN002, ANN003
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(HTTPException) as failed:
        voice_routes.request_deepgram_speech("dg-key", speak_payload())

    assert failed.value.status_code == 504
