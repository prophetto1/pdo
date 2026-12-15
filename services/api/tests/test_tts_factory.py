from __future__ import annotations

import pytest
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.transcriptions.language import Language
from pydantic import SecretStr, ValidationError

from app.voice_runtime.contracts import (
    CartesiaTtsRuntimeConfig,
    ResolvedVoiceCredential,
    VoiceRuntimeError,
)
from app.voice_runtime.service_factory import build_tts_service


VOICE_ID = "71a7ad14-091c-4e8e-a314-022ece01c121"
SENTINEL = "pdo-test-cartesia-key-never-log"


def _credential(provider_id: str = "cartesia", key: str = SENTINEL) -> ResolvedVoiceCredential:
    return ResolvedVoiceCredential(provider_id=provider_id, api_key=SecretStr(key))


def test_cartesia_config_is_finite_and_immutable() -> None:
    config = CartesiaTtsRuntimeConfig(voice_id=VOICE_ID)
    assert config.model_dump() == {
        "service_id": "cartesia.websocket-tts",
        "model": "sonic-3.5",
        "voice_id": VOICE_ID,
        "sample_rate": 24000,
        "language": "en",
        "speed": 1.0,
        "encoding": "pcm_s16le",
        "container": "raw",
    }
    with pytest.raises(ValidationError):
        config.voice_id = "different"  # type: ignore[misc]


@pytest.mark.parametrize(
    "payload",
    [
        {"voice_id": ""},
        {"voice_id": "not an exact id"},
        {"voice_id": VOICE_ID, "model": "sonic-2"},
        {"voice_id": VOICE_ID, "speed": 0.59},
        {"voice_id": VOICE_ID, "speed": 1.51},
        {"voice_id": VOICE_ID, "endpoint": "wss://unapproved.invalid"},
    ],
)
def test_cartesia_config_rejects_unreviewed_values(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CartesiaTtsRuntimeConfig.model_validate(payload)


def test_factory_constructs_cartesia_without_connecting(monkeypatch) -> None:
    network_called = False

    async def forbidden_network(*_args, **_kwargs):
        nonlocal network_called
        network_called = True
        raise AssertionError("construction must not connect")

    monkeypatch.setattr(
        "pipecat.services.websocket_service.websocket_connect",
        forbidden_network,
    )
    service = build_tts_service(
        "cartesia.websocket-tts",
        CartesiaTtsRuntimeConfig(voice_id=VOICE_ID),
        _credential(),
    )
    assert isinstance(service, CartesiaTTSService)
    assert service._init_sample_rate == 24000
    assert service._settings.model == "sonic-3.5"
    assert service._settings.voice == VOICE_ID
    assert service._settings.language == Language.EN
    assert service._settings.generation_config.speed == 1.0
    assert service._output_encoding == "pcm_s16le"
    assert service._output_container == "raw"
    assert network_called is False


def test_factory_rejects_soniox_tts_and_redacts_cartesia_secret(capsys) -> None:
    with pytest.raises(VoiceRuntimeError, match="not supported") as old_path:
        build_tts_service(
            "soniox.tts",
            CartesiaTtsRuntimeConfig(voice_id=VOICE_ID),
            _credential(),
        )
    with pytest.raises(VoiceRuntimeError, match="credential provider") as wrong_provider:
        build_tts_service(
            "cartesia.websocket-tts",
            CartesiaTtsRuntimeConfig(voice_id=VOICE_ID),
            _credential(provider_id="soniox"),
        )
    rendered = f"{old_path.value} {wrong_provider.value} {capsys.readouterr()}"
    assert SENTINEL not in rendered

