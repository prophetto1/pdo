from __future__ import annotations

import ast
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

from pipecat.frames.frames import ErrorFrame, TTSAudioRawFrame
import pytest
from pydantic import ValidationError

from app.voice_runtime.contracts import NeuTtsRuntimeConfig, VoiceRuntimeError
from app.voice_runtime.neutts_service import (
    NeuTtsWorkerError,
    NeuTtsWorkerSupervisor,
    PdoNeuTTSService,
    minimal_neutts_environment,
)
from app.voice_runtime.neutts_worker import (
    NeuTtsAudioEvent,
    NeuTtsDoneEvent,
    NeuTtsReadyEvent,
    NeuTtsSynthesizeCommand,
    decode_neutts_audio_event,
    parse_neutts_worker_event,
)
from app.voice_runtime.service_factory import build_local_tts_service


FIXTURES = Path(__file__).parent / "fixtures" / "voice"


class _FakeStdin:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.closed = False

    def write(self, value: bytes) -> None:
        self.writes.append(value)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _FakeReader:
    def __init__(self, values: list[bytes] | None = None) -> None:
        self._values = list(values or [])

    async def readline(self) -> bytes:
        return self._values.pop(0) if self._values else b""

    async def read(self, _size: int) -> bytes:
        return self._values.pop(0) if self._values else b""


class _FakeProcess:
    def __init__(self, stdout_lines: list[bytes] | None = None) -> None:
        self.pid = 424242
        self.returncode: int | None = None
        self.stdin = _FakeStdin()
        self.stdout = _FakeReader(stdout_lines)
        self.stderr = _FakeReader()
        self.killed = False

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


def _fixture_lines(name: str) -> list[bytes]:
    return [
        line.encode("utf-8") + b"\n"
        for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines()
    ]


async def _collect(service: PdoNeuTTSService, text: str = "bounded input"):
    return [frame async for frame in service.run_tts(text, "context-1")]


def test_protocol_fixture_is_strict_and_pcm_shape_is_verified() -> None:
    lines = _fixture_lines("neutts-worker-protocol-v1.jsonl")

    ready = parse_neutts_worker_event(lines[0])
    audio = parse_neutts_worker_event(lines[1])
    done = parse_neutts_worker_event(lines[2])

    assert isinstance(ready, NeuTtsReadyEvent)
    assert isinstance(audio, NeuTtsAudioEvent)
    assert decode_neutts_audio_event(audio) == b"\x00\x01\x02\x03"
    assert isinstance(done, NeuTtsDoneEvent)
    assert done.chunk_count == 1
    assert done.sample_count == 2


def test_invalid_protocol_fixture_rejects_extra_fields_and_false_pcm_shape() -> None:
    lines = _fixture_lines("neutts-worker-protocol-v1.invalid.jsonl")

    with pytest.raises(ValueError, match="voice.local_worker_protocol_failed"):
        parse_neutts_worker_event(lines[0])

    audio = parse_neutts_worker_event(lines[1])
    assert isinstance(audio, NeuTtsAudioEvent)
    with pytest.raises(ValueError, match="voice.local_worker_protocol_failed"):
        decode_neutts_audio_event(audio)


def test_public_command_schema_has_no_launcher_or_asset_options() -> None:
    properties = set(NeuTtsSynthesizeCommand.model_json_schema()["properties"])

    assert properties == {
        "schema_version",
        "type",
        "protocol_version",
        "request_id",
        "service_id",
        "model_id",
        "voice_id",
        "sample_rate",
        "channels",
        "sample_width_bytes",
        "text",
    }
    with pytest.raises(ValidationError):
        NeuTtsSynthesizeCommand.model_validate(
            {
                "request_id": "request-1",
                "text": "hello",
                "module": "attacker.module",
            }
        )


def test_worker_runtime_import_is_lazy_and_modules_have_no_content_logger_or_file_sink() -> None:
    api_root = Path(__file__).parents[1]
    worker_source = (api_root / "app" / "voice_runtime" / "neutts_worker.py").read_text(
        encoding="utf-8"
    )
    service_source = (api_root / "app" / "voice_runtime" / "neutts_service.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(worker_source)
    top_level_imports = [
        node
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ]

    assert all(
        not (
            isinstance(node, ast.ImportFrom)
            and node.module is not None
            and node.module.startswith("neutts")
        )
        for node in top_level_imports
    )
    combined = worker_source + service_source
    for forbidden in ("logger.", "logging.", "print(", "sf.write(", ".write_text(", ".write_bytes("):
        assert forbidden not in combined


def test_secret_free_offline_worker_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-cross")
    monkeypatch.setenv("DATABASE_URL", "must-not-cross")
    monkeypatch.setenv("SOPS_AGE_KEY", "must-not-cross")
    data_dir = tmp_path / "server-data"
    data_dir.mkdir()

    env = minimal_neutts_environment(data_dir)

    assert "OPENAI_API_KEY" not in env
    assert "DATABASE_URL" not in env
    assert "SOPS_AGE_KEY" not in env
    assert env["HF_HUB_OFFLINE"] == "1"
    assert env["TRANSFORMERS_OFFLINE"] == "1"
    assert env["PDO_NEUTTS_DATA_DIR"] == str(data_dir.resolve())


def test_supervisor_streams_only_matching_ordered_pcm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lines = _fixture_lines("neutts-worker-protocol-v1.jsonl")[1:]
    process = _FakeProcess(lines)
    supervisor = NeuTtsWorkerSupervisor(
        data_dir=tmp_path,
        config=NeuTtsRuntimeConfig(),
    )

    async def ensure_started():
        return process

    monkeypatch.setattr(supervisor, "_ensure_started", ensure_started)
    monkeypatch.setattr(
        "app.voice_runtime.neutts_service.uuid.uuid4",
        lambda: SimpleNamespace(hex="fixture-request-1"),
    )

    async def run() -> list[bytes]:
        return [chunk async for chunk in supervisor.synthesize("not persisted")]

    chunks = asyncio.run(run())

    assert chunks == [b"\x00\x01\x02\x03"]
    command = json.loads(process.stdin.writes[0])
    assert command["type"] == "synthesize"
    assert command["text"] == "not persisted"
    assert not ({"command", "module", "path", "options"} & set(command))


@pytest.mark.parametrize(
    ("event", "expected_code"),
    [
        (
            b'{"schema_version":"pdo.neutts-worker.v1","type":"audio","request_id":"wrong","sequence":0,"sample_count":2,"audio_base64":"AAECAw=="}\n',
            "voice.local_worker_protocol_failed",
        ),
        (b"not-json\n", "voice.local_worker_protocol_failed"),
    ],
)
def test_protocol_failure_terminates_worker_before_returning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    event: bytes,
    expected_code: str,
) -> None:
    process = _FakeProcess([event])
    supervisor = NeuTtsWorkerSupervisor(
        data_dir=tmp_path,
        config=NeuTtsRuntimeConfig(),
    )
    terminated = 0

    async def ensure_started():
        return process

    async def terminate():
        nonlocal terminated
        terminated += 1

    monkeypatch.setattr(supervisor, "_ensure_started", ensure_started)
    monkeypatch.setattr(supervisor, "_terminate_unlocked", terminate)
    monkeypatch.setattr(
        "app.voice_runtime.neutts_service.uuid.uuid4",
        lambda: SimpleNamespace(hex="fixture-request-1"),
    )

    async def run() -> None:
        with pytest.raises(NeuTtsWorkerError) as captured:
            _ = [chunk async for chunk in supervisor.synthesize("bounded")]
        assert captured.value.code == expected_code

    asyncio.run(run())
    assert terminated == 1


def test_timeout_terminates_worker_with_safe_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _FakeProcess()
    supervisor = NeuTtsWorkerSupervisor(
        data_dir=tmp_path,
        config=NeuTtsRuntimeConfig(),
    )
    terminated = 0

    async def ensure_started():
        return process

    async def timeout_event(_process):
        raise TimeoutError

    async def terminate():
        nonlocal terminated
        terminated += 1

    monkeypatch.setattr(supervisor, "_ensure_started", ensure_started)
    monkeypatch.setattr(supervisor, "_read_event", timeout_event)
    monkeypatch.setattr(supervisor, "_terminate_unlocked", terminate)

    async def run() -> None:
        with pytest.raises(NeuTtsWorkerError) as captured:
            _ = [chunk async for chunk in supervisor.synthesize("bounded")]
        assert captured.value.code == "voice.local_worker_timeout"

    asyncio.run(run())
    assert terminated == 1


def test_task_cancellation_terminates_worker_tree_and_remains_cancellation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _FakeProcess()
    supervisor = NeuTtsWorkerSupervisor(
        data_dir=tmp_path,
        config=NeuTtsRuntimeConfig(),
    )
    reading = asyncio.Event()
    terminated = 0

    async def ensure_started():
        return process

    async def wait_forever(_process):
        reading.set()
        await asyncio.Event().wait()

    async def terminate():
        nonlocal terminated
        terminated += 1

    monkeypatch.setattr(supervisor, "_ensure_started", ensure_started)
    monkeypatch.setattr(supervisor, "_read_event", wait_forever)
    monkeypatch.setattr(supervisor, "_terminate_unlocked", terminate)

    async def run() -> None:
        stream = supervisor.synthesize("bounded")
        task = asyncio.create_task(anext(stream))
        await reading.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await stream.aclose()

    asyncio.run(run())
    assert terminated == 1


def test_external_cancel_is_not_blocked_by_active_synthesis_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _FakeProcess()
    supervisor = NeuTtsWorkerSupervisor(
        data_dir=tmp_path,
        config=NeuTtsRuntimeConfig(),
    )
    reading = asyncio.Event()
    released = asyncio.Event()
    terminated = 0

    async def ensure_started():
        return process

    async def blocked_read(_process):
        reading.set()
        await released.wait()
        raise ConnectionError

    async def terminate():
        nonlocal terminated
        terminated += 1
        released.set()

    monkeypatch.setattr(supervisor, "_ensure_started", ensure_started)
    monkeypatch.setattr(supervisor, "_read_event", blocked_read)
    monkeypatch.setattr(supervisor, "_terminate_unlocked", terminate)

    async def run() -> None:
        stream = supervisor.synthesize("bounded")
        synthesis = asyncio.create_task(anext(stream))
        await reading.wait()
        await asyncio.wait_for(supervisor.cancel(), timeout=0.25)
        with pytest.raises(NeuTtsWorkerError) as captured:
            await synthesis
        assert captured.value.code == "voice.local_worker_protocol_failed"
        await stream.aclose()

    asyncio.run(run())
    assert terminated == 2


def test_windows_cleanup_uses_owned_process_tree_termination(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _FakeProcess()
    supervisor = NeuTtsWorkerSupervisor(
        data_dir=tmp_path,
        config=NeuTtsRuntimeConfig(),
    )
    supervisor._process = process  # type: ignore[assignment]
    calls: list[tuple[object, ...]] = []

    class Killer:
        async def wait(self) -> int:
            process.returncode = 1
            return 0

    async def create_process(*args, **_kwargs):
        calls.append(args)
        return Killer()

    monkeypatch.setattr("app.voice_runtime.neutts_service.platform.system", lambda: "Windows")
    monkeypatch.setattr(
        "app.voice_runtime.neutts_service.asyncio.create_subprocess_exec",
        create_process,
    )

    asyncio.run(supervisor.cleanup())

    assert calls == [("taskkill", "/PID", str(process.pid), "/T", "/F")]
    assert process.stdin.closed is True
    assert supervisor.active is False


def test_worker_resource_telemetry_is_balanced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ready = _fixture_lines("neutts-worker-protocol-v1.jsonl")[:1]
    process = _FakeProcess(ready)
    supervisor = NeuTtsWorkerSupervisor(
        data_dir=tmp_path,
        config=NeuTtsRuntimeConfig(),
    )
    deltas: list[int] = []

    async def create_process():
        return process

    monkeypatch.setattr(
        "app.voice_runtime.neutts_service.load_neutts_asset_bundle",
        lambda _data_dir: object(),
    )
    monkeypatch.setattr(supervisor, "_create_process", create_process)
    monkeypatch.setattr(
        "app.voice_runtime.neutts_service.add_voice_resource_delta",
        lambda _name, value, _attrs: deltas.append(value),
    )

    async def run() -> None:
        assert await supervisor._ensure_started() is process
        process.returncode = 0
        await supervisor.cleanup()

    asyncio.run(run())

    assert deltas == [1, -1]


class _StubSupervisor:
    def __init__(self, chunks: tuple[bytes, ...] = (), error: str | None = None) -> None:
        self.chunks = chunks
        self.error = error
        self.cancelled = 0
        self.cleaned = 0

    async def synthesize(self, _text: str):
        if self.error is not None:
            raise NeuTtsWorkerError(self.error)
        for chunk in self.chunks:
            yield chunk

    async def cancel(self) -> None:
        self.cancelled += 1

    async def cleanup(self) -> None:
        self.cleaned += 1


def test_pipecat_service_yields_typed_pcm_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = _StubSupervisor((b"\x00\x00\x01\x00", b"\x02\x00\x03\x00"))
    service = PdoNeuTTSService(
        config=NeuTtsRuntimeConfig(),
        data_dir=Path("unused"),
        supervisor=stub,  # type: ignore[arg-type]
    )

    async def no_metrics() -> None:
        return None

    monkeypatch.setattr(service, "stop_ttfb_metrics", no_metrics)
    frames = asyncio.run(_collect(service))

    assert len(frames) == 2
    assert all(isinstance(frame, TTSAudioRawFrame) for frame in frames)
    assert [frame.audio for frame in frames] == [
        b"\x00\x00\x01\x00",
        b"\x02\x00\x03\x00",
    ]
    assert all(frame.sample_rate == 24000 for frame in frames)
    assert all(frame.num_channels == 1 for frame in frames)
    assert all(frame.context_id == "context-1" for frame in frames)


def test_pipecat_service_emits_only_safe_error_code() -> None:
    secret_text = "private utterance that must not enter the error"
    stub = _StubSupervisor(error="voice.local_worker_timeout")
    service = PdoNeuTTSService(
        config=NeuTtsRuntimeConfig(),
        data_dir=Path("unused"),
        supervisor=stub,  # type: ignore[arg-type]
    )

    frames = asyncio.run(_collect(service, secret_text))

    assert len(frames) == 1
    assert isinstance(frames[0], ErrorFrame)
    assert frames[0].error == "voice.local_worker_timeout"
    assert secret_text not in repr(frames[0])


def test_local_factory_is_finite_and_has_no_credential_or_launcher_argument(tmp_path: Path) -> None:
    config = NeuTtsRuntimeConfig()

    service = build_local_tts_service("neutts.local", config, data_dir=tmp_path)

    assert isinstance(service, PdoNeuTTSService)
    with pytest.raises(VoiceRuntimeError, match="not supported"):
        build_local_tts_service("neuphonic.cloud", config, data_dir=tmp_path)
    asyncio.run(service.cleanup())
