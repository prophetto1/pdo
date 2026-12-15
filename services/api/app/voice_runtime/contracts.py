from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import math
from typing import Annotated, Any, Iterator, Literal, Mapping, TypeAlias

from opentelemetry.trace import Span, Status, StatusCode
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.observability import get_meter, get_tracer, validate_attrs


VoiceSampleRate: TypeAlias = Literal[8000, 16000, 24000, 44100, 48000]
CartesiaVoiceId: TypeAlias = Literal[
    "71a7ad14-091c-4e8e-a314-022ece01c121",
    "7cf0e2b1-8daf-4fe4-89ad-f6039398f359",
    "c45bc5ec-dc68-4feb-8829-6e6b2748095d",
]
VoiceRuntimeUnavailableReason: TypeAlias = Literal[
    "local_worker_missing",
    "runtime_probe_required",
]


class VoiceRuntimeError(RuntimeError):
    """Safe public error raised by the finite voice-runtime factory."""


@dataclass(frozen=True, slots=True)
class ResolvedVoiceCredential:
    """A callback-scoped speech credential with no lookup or persistence behavior."""

    provider_id: Literal["cartesia", "soniox"]
    api_key: SecretStr


class SonioxSttRuntimeConfig(BaseModel):
    """Finite PDO configuration for the pinned Soniox streaming STT adapter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    service_id: Literal["soniox.stt"] = "soniox.stt"
    model: Literal["stt-rt-v5"] = "stt-rt-v5"
    sample_rate: VoiceSampleRate = 16000
    language: Literal["en"] = "en"
    language_hints_strict: bool = True
    vad_force_turn_endpoint: bool = True
    should_interrupt: bool = True


class CartesiaTtsRuntimeConfig(BaseModel):
    """Finite PDO configuration for the reviewed Cartesia WebSocket TTS adapter."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    service_id: Literal["cartesia.websocket-tts"] = "cartesia.websocket-tts"
    model: Literal["sonic-3.5"] = "sonic-3.5"
    voice_id: CartesiaVoiceId
    sample_rate: VoiceSampleRate = 24000
    language: Literal["en"] = "en"
    speed: float = Field(default=1.0, ge=0.6, le=1.5, allow_inf_nan=False)
    encoding: Literal["pcm_s16le"] = "pcm_s16le"
    container: Literal["raw"] = "raw"


class NeuTtsRuntimeConfig(BaseModel):
    """Finite public-safe configuration for PDO's private NeuTTS worker."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    service_id: Literal["neutts.local"] = "neutts.local"
    model: Literal["neutts-air-q4-gguf"] = "neutts-air-q4-gguf"
    voice_id: Literal["pdo-neutts-reference-v1"] = "pdo-neutts-reference-v1"
    sample_rate: Literal[24000] = 24000
    channels: Literal[1] = 1
    sample_width_bytes: Literal[2] = 2
    max_text_chars: Annotated[int, Field(ge=1, le=2000)] = 2000
    synthesis_timeout_seconds: Annotated[float, Field(ge=1, le=120, allow_inf_nan=False)] = 45


@dataclass(frozen=True, slots=True)
class VoiceRuntimeReadiness:
    """Fail-closed readiness facts for an unmounted private voice adapter."""

    service_id: Literal["neutts.local"]
    packaged: bool
    runtime_verified: Literal[False]
    reason_code: VoiceRuntimeUnavailableReason
    detail: str
    prerequisites: tuple[str, ...] = ()


VOICE_SPAN_NAMES = frozenset(
    {
        "voice.profile.resolve",
        "voice.profile.verify",
        "voice.session.create",
        "voice.session.offer",
        "voice.pipeline.turn",
        "voice.stt.stream",
        "voice.agent_bridge.turn",
        "voice.tts.stream",
        "voice.session.stop",
    }
)
VOICE_COUNTER_NAMES = frozenset(
    {
        "pdo.voice.sessions",
        "pdo.voice.turns",
        "pdo.voice.service_role.rejections",
    }
)
VOICE_UP_DOWN_COUNTER_NAMES = frozenset(
    {
        "pdo.voice.sessions.active",
        "pdo.voice.local_workers.active",
    }
)
VOICE_HISTOGRAM_NAMES = frozenset(
    {
        "pdo.voice.stt.first_partial_ms",
        "pdo.voice.stt.final_ms",
        "pdo.voice.agent.ttft_ms",
        "pdo.voice.tts.first_audio_ms",
        "pdo.voice.interruption.stop_ms",
        "pdo.voice.session.duration_ms",
    }
)

_TRACE_ATTRIBUTE_KEYS = frozenset(
    {
        "voice.capability",
        "voice.provider_id",
        "voice.service_id",
        "voice.model_id",
        "voice.variant_id",
        "voice.voice_id",
        "voice.role_id",
        "voice.transport",
        "voice.result",
        "voice.reason_code",
        "voice.phase",
        "voice.turn_strategy",
        "voice.profile_revision_present",
        "voice.role_revision_present",
        "voice.session_revision_present",
        "voice.reconnect_episode_count",
        "voice.turn_count",
    }
)
_METRIC_ATTRIBUTE_KEYS = frozenset(
    {
        "voice.capability",
        "voice.provider_id",
        "voice.service_id",
        "voice.role_id",
        "voice.transport",
        "voice.result",
        "voice.reason_code",
    }
)
_MAX_ATTRIBUTE_LENGTH = 160


@dataclass(frozen=True, slots=True)
class _VoiceInstruments:
    counters: Mapping[str, Any]
    up_down_counters: Mapping[str, Any]
    histograms: Mapping[str, Any]


_INSTRUMENTS: _VoiceInstruments | None = None


def _voice_instruments() -> _VoiceInstruments:
    global _INSTRUMENTS
    if _INSTRUMENTS is None:
        meter = get_meter()
        _INSTRUMENTS = _VoiceInstruments(
            counters={
                name: meter.create_counter(name, description=f"PDO voice metric {name}")
                for name in sorted(VOICE_COUNTER_NAMES)
            },
            up_down_counters={
                name: meter.create_up_down_counter(
                    name,
                    description=f"PDO voice resource metric {name}",
                )
                for name in sorted(VOICE_UP_DOWN_COUNTER_NAMES)
            },
            histograms={
                name: meter.create_histogram(
                    name,
                    unit="ms",
                    description=f"PDO voice latency metric {name}",
                )
                for name in sorted(VOICE_HISTOGRAM_NAMES)
            },
        )
    return _INSTRUMENTS


def _bounded_attributes(
    attrs: Mapping[str, object] | None,
    *,
    metric: bool,
) -> dict[str, str | bool | int | float]:
    if attrs is None:
        return {}
    validated = validate_attrs(attrs)
    allowed = _METRIC_ATTRIBUTE_KEYS if metric else _TRACE_ATTRIBUTE_KEYS
    bounded: dict[str, str | bool | int | float] = {}
    for key, value in validated.items():
        if key not in allowed:
            raise ValueError(f"voice telemetry attribute {key!r} is not allowed")
        if isinstance(value, bool):
            bounded[key] = value
        elif isinstance(value, int):
            if abs(value) > 1_000_000:
                raise ValueError(f"voice telemetry integer {key!r} is out of bounds")
            bounded[key] = value
        elif isinstance(value, float):
            if not math.isfinite(value) or abs(value) > 86_400_000:
                raise ValueError(f"voice telemetry number {key!r} is out of bounds")
            bounded[key] = value
        elif isinstance(value, str):
            normalized = value.strip()
            if not normalized or len(normalized) > _MAX_ATTRIBUTE_LENGTH:
                raise ValueError(f"voice telemetry string {key!r} is out of bounds")
            bounded[key] = normalized
        else:
            raise TypeError(f"voice telemetry attribute {key!r} must be scalar")
    return bounded


@contextmanager
def voice_span(
    name: str,
    attrs: Mapping[str, object] | None = None,
) -> Iterator[Span]:
    if name not in VOICE_SPAN_NAMES:
        raise ValueError(f"unknown voice span {name!r}")
    bounded = _bounded_attributes(attrs, metric=False)
    tracer = get_tracer()
    with tracer.start_as_current_span(
        name,
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        for key, value in bounded.items():
            span.set_attribute(key, value)
        try:
            yield span
        except BaseException:
            span.set_status(Status(StatusCode.ERROR))
            raise


def set_voice_span_result(
    span: Span,
    *,
    result: str,
    reason_code: str | None = None,
) -> None:
    attrs: dict[str, object] = {"voice.result": result}
    if reason_code is not None:
        attrs["voice.reason_code"] = reason_code
    for key, value in _bounded_attributes(attrs, metric=False).items():
        span.set_attribute(key, value)
    if result in {"failed", "rejected", "cancelled"}:
        span.set_status(Status(StatusCode.ERROR))
    else:
        span.set_status(Status(StatusCode.OK))


def add_voice_counter(
    name: str,
    value: int = 1,
    attrs: Mapping[str, object] | None = None,
) -> None:
    if name not in VOICE_COUNTER_NAMES:
        raise ValueError(f"unknown voice counter {name!r}")
    if value <= 0 or value > 1_000_000:
        raise ValueError("voice counter increments must be positive and bounded")
    _voice_instruments().counters[name].add(
        value,
        _bounded_attributes(attrs, metric=True),
    )


def add_voice_resource_delta(
    name: str,
    value: int,
    attrs: Mapping[str, object] | None = None,
) -> None:
    if name not in VOICE_UP_DOWN_COUNTER_NAMES:
        raise ValueError(f"unknown voice resource counter {name!r}")
    if value == 0 or abs(value) > 1_000_000:
        raise ValueError("voice resource deltas must be non-zero and bounded")
    _voice_instruments().up_down_counters[name].add(
        value,
        _bounded_attributes(attrs, metric=True),
    )


def record_voice_histogram(
    name: str,
    value_ms: float,
    attrs: Mapping[str, object] | None = None,
) -> None:
    if name not in VOICE_HISTOGRAM_NAMES:
        raise ValueError(f"unknown voice histogram {name!r}")
    value = float(value_ms)
    if not math.isfinite(value) or value < 0 or value > 86_400_000:
        raise ValueError("voice latency must be a finite bounded millisecond value")
    _voice_instruments().histograms[name].record(
        value,
        _bounded_attributes(attrs, metric=True),
    )


def _reset_voice_instruments_for_tests() -> None:
    global _INSTRUMENTS
    _INSTRUMENTS = None
