"""Finite NDJSON worker for PDO's custody-validated NeuTTS Local assets.

This module is safe to import in the API process. The optional NeuTTS and NumPy
runtime imports occur only inside the child-process backend initializer.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys
from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from app.voice_runtime.neutts import (
    NEUTTS_LOCAL_SERVICE_ID,
    NEUTTS_MODEL_ID,
    NEUTTS_PROTOCOL_VERSION,
    NEUTTS_SAMPLE_RATE,
    NEUTTS_VOICE_ID,
    NeuTtsAssetBundle,
    load_neutts_asset_bundle,
)


NEUTTS_WORKER_SCHEMA_VERSION: Literal["pdo.neutts-worker.v1"] = "pdo.neutts-worker.v1"
NEUTTS_WORKER_DATA_DIR_ENV = "PDO_NEUTTS_DATA_DIR"
MAX_NEUTTS_COMMAND_LINE_BYTES = 16 * 1024
MAX_NEUTTS_EVENT_LINE_BYTES = 512 * 1024
MAX_NEUTTS_AUDIO_CHUNK_BYTES = 256 * 1024
MAX_NEUTTS_AUDIO_BYTES = NEUTTS_SAMPLE_RATE * 2 * 120
MAX_NEUTTS_AUDIO_CHUNKS = 4096
_MAX_REQUEST_ID_CHARS = 128


class _WorkerModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    schema_version: Literal["pdo.neutts-worker.v1"] = NEUTTS_WORKER_SCHEMA_VERSION


class NeuTtsSynthesizeCommand(_WorkerModel):
    type: Literal["synthesize"] = "synthesize"
    protocol_version: Literal[1] = NEUTTS_PROTOCOL_VERSION
    request_id: str = Field(min_length=1, max_length=_MAX_REQUEST_ID_CHARS, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    service_id: Literal["neutts.local"] = NEUTTS_LOCAL_SERVICE_ID
    model_id: Literal["neutts-air-q4-gguf"] = NEUTTS_MODEL_ID
    voice_id: Literal["pdo-neutts-reference-v1"] = NEUTTS_VOICE_ID
    sample_rate: Literal[24000] = NEUTTS_SAMPLE_RATE
    channels: Literal[1] = 1
    sample_width_bytes: Literal[2] = 2
    text: str = Field(min_length=1, max_length=2000)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("synthesis text is invalid")
        return value


class NeuTtsReadyEvent(_WorkerModel):
    type: Literal["ready"] = "ready"
    protocol_version: Literal[1] = NEUTTS_PROTOCOL_VERSION
    service_id: Literal["neutts.local"] = NEUTTS_LOCAL_SERVICE_ID
    model_id: Literal["neutts-air-q4-gguf"] = NEUTTS_MODEL_ID
    voice_id: Literal["pdo-neutts-reference-v1"] = NEUTTS_VOICE_ID
    sample_rate: Literal[24000] = NEUTTS_SAMPLE_RATE
    channels: Literal[1] = 1
    sample_width_bytes: Literal[2] = 2


class NeuTtsAudioEvent(_WorkerModel):
    type: Literal["audio"] = "audio"
    request_id: str = Field(min_length=1, max_length=_MAX_REQUEST_ID_CHARS, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    sequence: int = Field(ge=0, lt=MAX_NEUTTS_AUDIO_CHUNKS)
    sample_count: int = Field(gt=0, le=MAX_NEUTTS_AUDIO_CHUNK_BYTES // 2)
    audio_base64: str = Field(min_length=4, max_length=((MAX_NEUTTS_AUDIO_CHUNK_BYTES + 2) // 3) * 4)


class NeuTtsDoneEvent(_WorkerModel):
    type: Literal["done"] = "done"
    request_id: str = Field(min_length=1, max_length=_MAX_REQUEST_ID_CHARS, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    chunk_count: int = Field(gt=0, le=MAX_NEUTTS_AUDIO_CHUNKS)
    sample_count: int = Field(gt=0, le=MAX_NEUTTS_AUDIO_BYTES // 2)


WorkerSafeErrorCode: TypeAlias = Literal[
    "voice.local_worker_cancelled",
    "voice.local_worker_output_limit",
    "voice.local_worker_protocol_failed",
    "voice.local_worker_synthesis_failed",
    "voice.local_worker_unavailable",
]


class NeuTtsErrorEvent(_WorkerModel):
    type: Literal["error"] = "error"
    request_id: str = Field(min_length=1, max_length=_MAX_REQUEST_ID_CHARS, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    safe_error_code: WorkerSafeErrorCode


class NeuTtsCancelledEvent(_WorkerModel):
    type: Literal["cancelled"] = "cancelled"
    request_id: str = Field(min_length=1, max_length=_MAX_REQUEST_ID_CHARS, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    safe_error_code: Literal["voice.local_worker_cancelled"] = "voice.local_worker_cancelled"


class NeuTtsFatalEvent(_WorkerModel):
    type: Literal["fatal"] = "fatal"
    safe_error_code: Literal[
        "voice.local_worker_protocol_failed",
        "voice.local_worker_unavailable",
    ]


NeuTtsWorkerEvent: TypeAlias = Annotated[
    NeuTtsReadyEvent
    | NeuTtsAudioEvent
    | NeuTtsDoneEvent
    | NeuTtsErrorEvent
    | NeuTtsCancelledEvent
    | NeuTtsFatalEvent,
    Field(discriminator="type"),
]
NEUTTS_WORKER_EVENT_ADAPTER = TypeAdapter(NeuTtsWorkerEvent)


class _NeuTtsBackend:
    """Child-process-only adapter over the official NeuTTS Python API."""

    def __init__(self, bundle: NeuTtsAssetBundle) -> None:
        os.environ.update(
            {
                "HF_DATASETS_OFFLINE": "1",
                "HF_HUB_DISABLE_TELEMETRY": "1",
                "HF_HUB_OFFLINE": "1",
                "TRANSFORMERS_OFFLINE": "1",
            }
        )
        from neutts import NeuTTS  # type: ignore[import-not-found]

        self._numpy = __import__("numpy")
        self._bundle = bundle
        self._reference_text = bundle.reference_text.read_text(encoding="utf-8").strip()
        self._tts = NeuTTS(
            backbone_repo=str(bundle.backbone_directory),
            backbone_device="cpu",
            codec_repo=str(bundle.codec_directory),
            codec_device="cpu",
        )
        self._reference_codes = self._tts.encode_reference(str(bundle.reference_audio))

    def synthesize(self, text: str):
        return self._tts.infer_stream(text, self._reference_codes, self._reference_text)

    def pcm16(self, chunk: object) -> bytes:
        audio = self._numpy.asarray(chunk, dtype=self._numpy.float32).reshape(-1)
        if audio.size == 0 or not self._numpy.isfinite(audio).all():
            raise ValueError("invalid audio")
        audio = self._numpy.clip(audio, -1.0, 1.0)
        return (audio * 32767.0).astype("<i2").tobytes()


def parse_neutts_worker_event(line: bytes | str) -> NeuTtsWorkerEvent:
    """Parse one strict bounded worker event for the API-side supervisor."""

    raw = line.encode("utf-8") if isinstance(line, str) else line
    if not raw or len(raw) > MAX_NEUTTS_EVENT_LINE_BYTES or b"\x00" in raw:
        raise ValueError("voice.local_worker_protocol_failed")
    try:
        return NEUTTS_WORKER_EVENT_ADAPTER.validate_json(raw, strict=True)
    except ValueError as error:
        raise ValueError("voice.local_worker_protocol_failed") from error


def decode_neutts_audio_event(event: NeuTtsAudioEvent) -> bytes:
    """Decode one PCM16 event while enforcing its declared byte shape."""

    try:
        audio = base64.b64decode(event.audio_base64, validate=True)
    except (ValueError, TypeError) as error:
        raise ValueError("voice.local_worker_protocol_failed") from error
    if (
        not audio
        or len(audio) > MAX_NEUTTS_AUDIO_CHUNK_BYTES
        or len(audio) != event.sample_count * 2
        or len(audio) % 2
    ):
        raise ValueError("voice.local_worker_protocol_failed")
    return audio


def _write_event(event: _WorkerModel) -> None:
    encoded = json.dumps(event.model_dump(mode="json"), separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_NEUTTS_EVENT_LINE_BYTES:
        raise ValueError("voice.local_worker_output_limit")
    sys.stdout.write(encoded + "\n")
    sys.stdout.flush()


def _initialize_backend() -> _NeuTtsBackend:
    raw_data_dir = os.environ.get(NEUTTS_WORKER_DATA_DIR_ENV, "")
    if not raw_data_dir or "\x00" in raw_data_dir:
        raise ValueError("voice.local_worker_unavailable")
    data_dir = Path(raw_data_dir)
    if not data_dir.is_absolute() or not data_dir.is_dir():
        raise ValueError("voice.local_worker_unavailable")
    return _NeuTtsBackend(load_neutts_asset_bundle(data_dir))


def _read_command() -> NeuTtsSynthesizeCommand | None:
    line = sys.stdin.buffer.readline(MAX_NEUTTS_COMMAND_LINE_BYTES + 1)
    if not line:
        return None
    if len(line) > MAX_NEUTTS_COMMAND_LINE_BYTES or not line.endswith(b"\n") or b"\x00" in line:
        raise ValueError("voice.local_worker_protocol_failed")
    try:
        return NeuTtsSynthesizeCommand.model_validate_json(line, strict=True)
    except ValueError as error:
        raise ValueError("voice.local_worker_protocol_failed") from error


def _serve() -> int:
    try:
        backend = _initialize_backend()
    except BaseException:
        _write_event(NeuTtsFatalEvent(safe_error_code="voice.local_worker_unavailable"))
        return 1

    _write_event(NeuTtsReadyEvent())
    while True:
        try:
            command = _read_command()
        except BaseException:
            _write_event(NeuTtsFatalEvent(safe_error_code="voice.local_worker_protocol_failed"))
            return 2
        if command is None:
            return 0

        chunks = 0
        samples = 0
        try:
            for value in backend.synthesize(command.text):
                audio = backend.pcm16(value)
                if not audio:
                    continue
                chunks += 1
                samples += len(audio) // 2
                if (
                    chunks > MAX_NEUTTS_AUDIO_CHUNKS
                    or len(audio) > MAX_NEUTTS_AUDIO_CHUNK_BYTES
                    or samples * 2 > MAX_NEUTTS_AUDIO_BYTES
                ):
                    _write_event(
                        NeuTtsErrorEvent(
                            request_id=command.request_id,
                            safe_error_code="voice.local_worker_output_limit",
                        )
                    )
                    return 3
                _write_event(
                    NeuTtsAudioEvent(
                        request_id=command.request_id,
                        sequence=chunks - 1,
                        sample_count=len(audio) // 2,
                        audio_base64=base64.b64encode(audio).decode("ascii"),
                    )
                )
            if chunks == 0 or samples == 0:
                raise ValueError("empty synthesis")
            _write_event(
                NeuTtsDoneEvent(
                    request_id=command.request_id,
                    chunk_count=chunks,
                    sample_count=samples,
                )
            )
        except BaseException:
            _write_event(
                NeuTtsErrorEvent(
                    request_id=command.request_id,
                    safe_error_code="voice.local_worker_synthesis_failed",
                )
            )
            return 4


def main() -> int:
    """Run the worker without ever emitting content, paths, or exception details."""

    try:
        return _serve()
    except BaseException:
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
