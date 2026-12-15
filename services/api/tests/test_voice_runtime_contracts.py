from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.soniox.stt import SonioxSTTService
from pipecat.transcriptions.language import Language
from pydantic import SecretStr, ValidationError

from app.voice_runtime.contracts import (
    ResolvedVoiceCredential,
    CartesiaTtsRuntimeConfig,
    SonioxSttRuntimeConfig,
    VoiceRuntimeError,
)
from app.voice_runtime.service_factory import build_stt_service, build_tts_service


SENTINEL_KEY = "pdo-test-speech-key-never-log-7c8824"
VOICE_ID = "71a7ad14-091c-4e8e-a314-022ece01c121"


def _credential(provider_id: str = "soniox", key: str = SENTINEL_KEY):
    return ResolvedVoiceCredential(provider_id=provider_id, api_key=SecretStr(key))


def test_runtime_configs_have_finite_immutable_defaults() -> None:
    stt = SonioxSttRuntimeConfig()
    tts = CartesiaTtsRuntimeConfig(voice_id=VOICE_ID)

    assert stt.model_dump() == {
        "service_id": "soniox.stt",
        "model": "stt-rt-v5",
        "sample_rate": 16000,
        "language": "en",
        "language_hints_strict": True,
        "vad_force_turn_endpoint": True,
        "should_interrupt": True,
    }
    assert tts.model_dump() == {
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
        stt.sample_rate = 24000  # type: ignore[misc]
    with pytest.raises(ValidationError):
        tts.voice_id = "different"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("config_type", "payload"),
    [
        (SonioxSttRuntimeConfig, {"service_id": "unknown.stt"}),
        (SonioxSttRuntimeConfig, {"model": "legacy-model"}),
        (SonioxSttRuntimeConfig, {"sample_rate": 12345}),
        (SonioxSttRuntimeConfig, {"language": "fr"}),
        (SonioxSttRuntimeConfig, {"url": "wss://unapproved.invalid"}),
        (SonioxSttRuntimeConfig, {"command": "run-anything"}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "service_id": "unknown.tts"}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "model": "legacy-model"}),
        (CartesiaTtsRuntimeConfig, {"voice_id": "   "}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "sample_rate": 12345}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "language": "fr"}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "speed": 0.59}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "speed": 1.51}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "speed": float("nan")}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "speed": float("inf")}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "encoding": "mp3"}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "url": "wss://unapproved.invalid"}),
        (CartesiaTtsRuntimeConfig, {"voice_id": VOICE_ID, "command": "run-anything"}),
    ],
)
def test_runtime_configs_reject_unapproved_values(
    config_type: type[SonioxSttRuntimeConfig] | type[CartesiaTtsRuntimeConfig],
    payload: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        config_type.model_validate(payload)


def test_credential_representation_and_factory_errors_redact_secret(capsys) -> None:
    credential = _credential()

    assert SENTINEL_KEY not in repr(credential)
    assert SENTINEL_KEY not in str(credential.api_key)

    with pytest.raises(VoiceRuntimeError, match="not supported") as unknown_error:
        build_stt_service("unknown.stt", SonioxSttRuntimeConfig(), credential)
    with pytest.raises(VoiceRuntimeError, match="credential provider") as provider_error:
        build_tts_service(
            "cartesia.websocket-tts",
            CartesiaTtsRuntimeConfig(voice_id=VOICE_ID),
            _credential(provider_id="another-provider"),
        )
    with pytest.raises(VoiceRuntimeError, match="credential is empty") as empty_error:
        build_stt_service(
            "soniox.stt",
            SonioxSttRuntimeConfig(),
            _credential(key=""),
        )

    rendered_errors = " ".join(
        str(error.value) for error in (unknown_error, provider_error, empty_error)
    )
    captured = capsys.readouterr()
    assert SENTINEL_KEY not in rendered_errors
    assert SENTINEL_KEY not in captured.out
    assert SENTINEL_KEY not in captured.err


def test_factory_constructs_only_pinned_pipecat_services_without_network(monkeypatch) -> None:
    network_called = False

    async def forbidden_network(*_args, **_kwargs):
        nonlocal network_called
        network_called = True
        raise AssertionError("service construction must not connect")

    monkeypatch.setattr(
        "pipecat.services.websocket_service.websocket_connect",
        forbidden_network,
    )
    credential = _credential()
    stt = build_stt_service("soniox.stt", SonioxSttRuntimeConfig(), credential)
    tts = build_tts_service(
        "cartesia.websocket-tts",
        CartesiaTtsRuntimeConfig(voice_id=VOICE_ID),
        _credential(provider_id="cartesia"),
    )

    assert isinstance(stt, SonioxSTTService)
    assert stt._init_sample_rate == 16000
    assert stt.sample_rate == 0
    assert stt._settings.model == "stt-rt-v5"
    assert stt._settings.language_hints == [Language.EN]
    assert stt._settings.language_hints_strict is True
    assert stt._vad_force_turn_endpoint is True
    assert stt._should_interrupt is True

    assert isinstance(tts, CartesiaTTSService)
    assert tts._init_sample_rate == 24000
    assert tts.sample_rate == 0
    assert tts._settings.model == "sonic-3.5"
    assert tts._settings.voice == VOICE_ID
    assert tts._settings.language == Language.EN
    assert tts._settings.generation_config.speed == 1.0
    assert tts._output_encoding == "pcm_s16le"
    assert network_called is False


def test_voice_telemetry_names_attributes_and_values_are_exact_and_content_free(
    monkeypatch,
) -> None:
    from app.observability import ForbiddenAttributeError
    from app.voice_runtime import contracts as telemetry

    class FakeSpan:
        def __init__(self) -> None:
            self.attributes: dict[str, object] = {}
            self.statuses: list[object] = []

        def set_attribute(self, key: str, value: object) -> None:
            self.attributes[key] = value

        def set_status(self, status: object) -> None:
            self.statuses.append(status)

    class FakeSpanContext:
        def __init__(self, span: FakeSpan) -> None:
            self.span = span

        def __enter__(self) -> FakeSpan:
            return self.span

        def __exit__(self, *_args: object) -> None:
            return None

    class FakeTracer:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, object], FakeSpan]] = []

        def start_as_current_span(self, name: str, **kwargs: object) -> FakeSpanContext:
            span = FakeSpan()
            self.calls.append((name, kwargs, span))
            return FakeSpanContext(span)

    class FakeInstrument:
        def __init__(self, name: str) -> None:
            self.name = name
            self.calls: list[tuple[float, dict[str, object]]] = []

        def add(self, value: int, attrs: dict[str, object]) -> None:
            self.calls.append((value, attrs))

        def record(self, value: float, attrs: dict[str, object]) -> None:
            self.calls.append((value, attrs))

    class FakeMeter:
        def __init__(self) -> None:
            self.instruments: dict[str, FakeInstrument] = {}

        def _create(self, name: str, **_kwargs: object) -> FakeInstrument:
            instrument = FakeInstrument(name)
            self.instruments[name] = instrument
            return instrument

        create_counter = _create
        create_up_down_counter = _create
        create_histogram = _create

    tracer = FakeTracer()
    meter = FakeMeter()
    monkeypatch.setattr(telemetry, "_INSTRUMENTS", None)
    monkeypatch.setattr(telemetry, "get_tracer", lambda: tracer)
    monkeypatch.setattr(telemetry, "get_meter", lambda: meter)

    with telemetry.voice_span(
        "voice.session.create",
        {
            "voice.transport": "smallwebrtc",
            "voice.profile_revision_present": True,
        },
    ) as span:
        telemetry.set_voice_span_result(span, result="created")
    telemetry.add_voice_counter(
        "pdo.voice.sessions",
        attrs={"voice.transport": "smallwebrtc", "voice.result": "created"},
    )
    telemetry.add_voice_resource_delta(
        "pdo.voice.sessions.active",
        1,
        attrs={"voice.transport": "smallwebrtc"},
    )
    telemetry.record_voice_histogram(
        "pdo.voice.session.duration_ms",
        125.5,
        attrs={"voice.transport": "smallwebrtc", "voice.result": "stopped"},
    )

    assert tracer.calls[0][0] == "voice.session.create"
    assert tracer.calls[0][1] == {
        "record_exception": False,
        "set_status_on_exception": False,
    }
    assert tracer.calls[0][2].attributes == {
        "voice.transport": "smallwebrtc",
        "voice.profile_revision_present": True,
        "voice.result": "created",
    }
    assert set(meter.instruments) == (
        telemetry.VOICE_COUNTER_NAMES
        | telemetry.VOICE_UP_DOWN_COUNTER_NAMES
        | telemetry.VOICE_HISTOGRAM_NAMES
    )
    rendered = repr(tracer.calls) + repr(meter.instruments)
    assert SENTINEL_KEY not in rendered

    with pytest.raises(ValueError, match="not allowed"):
        telemetry.add_voice_counter(
            "pdo.voice.turns",
            attrs={"voice.session_public_id": "vs_private_dimension"},
        )
    with pytest.raises(ForbiddenAttributeError):
        with telemetry.voice_span("voice.session.offer", {"token": SENTINEL_KEY}):
            pass
    with pytest.raises(ValueError, match="finite bounded"):
        telemetry.record_voice_histogram("pdo.voice.agent.ttft_ms", float("inf"))
    with pytest.raises(ValueError, match="unknown voice span"):
        with telemetry.voice_span("voice.unreviewed"):
            pass


def test_every_locked_voice_instrument_has_a_voice_owned_emission_site() -> None:
    from app.voice_runtime import contracts as telemetry

    app_root = Path(__file__).resolve().parents[1] / "app"
    source_paths = (
        app_root / "voice_profiles.py",
        app_root / "voice_runtime" / "session_manager.py",
        app_root / "voice_runtime" / "pipeline.py",
        app_root / "voice_runtime" / "turn_committer.py",
        app_root / "voice_runtime" / "agent_bridge.py",
        app_root / "voice_runtime" / "soniox_stt.py",
        app_root / "voice_runtime" / "tts_factory.py",
    )
    source = "\n".join(path.read_text(encoding="utf-8") for path in source_paths)

    for name in (
        telemetry.VOICE_SPAN_NAMES
        | telemetry.VOICE_COUNTER_NAMES
        | telemetry.VOICE_UP_DOWN_COUNTER_NAMES
        | telemetry.VOICE_HISTOGRAM_NAMES
    ):
        assert f'"{name}"' in source

    for forbidden in (
        "offer_token",
        "transcript",
        "response_text",
        "audio_bytes",
        "api_key",
        "sdp",
        "ice_candidate",
    ):
        assert f'"voice.{forbidden}"' not in source
