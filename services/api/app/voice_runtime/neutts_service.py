"""Supervised Pipecat service for PDO's private NeuTTS Local worker."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import platform
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path
import signal
import sys
from typing import Any
import uuid

from pipecat.frames.frames import ErrorFrame, Frame, TTSAudioRawFrame
from pipecat.services.tts_service import TTSService

from app.voice_runtime.contracts import (
    NeuTtsRuntimeConfig,
    VoiceRuntimeError,
    add_voice_resource_delta,
)
from app.voice_runtime.neutts import load_neutts_asset_bundle
from app.voice_runtime.neutts_worker import (
    MAX_NEUTTS_AUDIO_BYTES,
    MAX_NEUTTS_AUDIO_CHUNKS,
    MAX_NEUTTS_EVENT_LINE_BYTES,
    NEUTTS_WORKER_DATA_DIR_ENV,
    NeuTtsAudioEvent,
    NeuTtsCancelledEvent,
    NeuTtsDoneEvent,
    NeuTtsErrorEvent,
    NeuTtsFatalEvent,
    NeuTtsReadyEvent,
    NeuTtsSynthesizeCommand,
    decode_neutts_audio_event,
    parse_neutts_worker_event,
)


DEFAULT_NEUTTS_STARTUP_TIMEOUT_SECONDS = 45.0
DEFAULT_NEUTTS_CANCEL_GRACE_SECONDS = 2.0
MAX_NEUTTS_STDERR_BYTES = 16 * 1024
_SAFE_ENV_KEYS = frozenset(
    {
        "APPDATA",
        "COMSPEC",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LOCALAPPDATA",
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "USERPROFILE",
        "VIRTUAL_ENV",
        "WINDIR",
    }
)


class NeuTtsWorkerError(VoiceRuntimeError):
    """Safe finite failure raised by the private worker supervisor."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def minimal_neutts_environment(data_dir: Path) -> dict[str, str]:
    """Build a secret-free offline environment for the fixed worker module."""

    resolved = data_dir.resolve(strict=True)
    if not resolved.is_dir():
        raise NeuTtsWorkerError("voice.local_worker_unavailable")
    env = {key: value for key, value in os.environ.items() if key.upper() in _SAFE_ENV_KEYS}
    env.update(
        {
            "HF_DATASETS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_HUB_OFFLINE": "1",
            "NO_COLOR": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
            "TOKENIZERS_PARALLELISM": "false",
            "TRANSFORMERS_OFFLINE": "1",
            NEUTTS_WORKER_DATA_DIR_ENV: str(resolved),
        }
    )
    return env


class NeuTtsWorkerSupervisor:
    """Own one reusable, serial NeuTTS child and its complete process tree."""

    def __init__(
        self,
        *,
        data_dir: Path,
        config: NeuTtsRuntimeConfig,
        startup_timeout_seconds: float = DEFAULT_NEUTTS_STARTUP_TIMEOUT_SECONDS,
        cancel_grace_seconds: float = DEFAULT_NEUTTS_CANCEL_GRACE_SECONDS,
    ) -> None:
        if not isinstance(config, NeuTtsRuntimeConfig):
            raise VoiceRuntimeError("The NeuTTS runtime configuration is invalid.")
        if startup_timeout_seconds <= 0 or cancel_grace_seconds <= 0:
            raise ValueError("NeuTTS worker deadlines must be positive")
        self._data_dir = data_dir.resolve()
        self._config = config
        self._startup_timeout_seconds = float(startup_timeout_seconds)
        self._cancel_grace_seconds = float(cancel_grace_seconds)
        self._process: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._resource_counted = False
        self._synthesis_lock = asyncio.Lock()
        self._termination_lock = asyncio.Lock()

    @property
    def active(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def synthesize(self, text: str) -> AsyncIterator[bytes]:
        """Yield strict mono PCM16 chunks; abort the tree on every incomplete request."""

        if not isinstance(text, str) or not text.strip() or "\x00" in text:
            raise NeuTtsWorkerError("voice.local_worker_request_invalid")
        if len(text) > self._config.max_text_chars:
            raise NeuTtsWorkerError("voice.local_worker_request_invalid")

        async with self._synthesis_lock:
            complete = False
            try:
                async with asyncio.timeout(self._config.synthesis_timeout_seconds):
                    process = await self._ensure_started()
                    request_id = uuid.uuid4().hex
                    command = NeuTtsSynthesizeCommand(
                        request_id=request_id,
                        text=text,
                    )
                    await self._write_command(process, command)

                    expected_sequence = 0
                    sample_count = 0
                    while True:
                        event = await self._read_event(process)
                        if isinstance(event, NeuTtsAudioEvent):
                            if event.request_id != request_id or event.sequence != expected_sequence:
                                raise NeuTtsWorkerError("voice.local_worker_protocol_failed")
                            audio = decode_neutts_audio_event(event)
                            expected_sequence += 1
                            sample_count += event.sample_count
                            if (
                                expected_sequence > MAX_NEUTTS_AUDIO_CHUNKS
                                or sample_count * 2 > MAX_NEUTTS_AUDIO_BYTES
                            ):
                                raise NeuTtsWorkerError("voice.local_worker_output_limit")
                            yield audio
                            continue
                        if isinstance(event, NeuTtsDoneEvent):
                            if (
                                event.request_id != request_id
                                or event.chunk_count != expected_sequence
                                or event.sample_count != sample_count
                            ):
                                raise NeuTtsWorkerError("voice.local_worker_protocol_failed")
                            complete = True
                            return
                        if isinstance(event, (NeuTtsErrorEvent, NeuTtsCancelledEvent)):
                            if event.request_id != request_id:
                                raise NeuTtsWorkerError("voice.local_worker_protocol_failed")
                            raise NeuTtsWorkerError(event.safe_error_code)
                        if isinstance(event, NeuTtsFatalEvent):
                            raise NeuTtsWorkerError(event.safe_error_code)
                        raise NeuTtsWorkerError("voice.local_worker_protocol_failed")
            except TimeoutError as error:
                raise NeuTtsWorkerError("voice.local_worker_timeout") from error
            except asyncio.CancelledError:
                raise
            except NeuTtsWorkerError:
                raise
            except (BrokenPipeError, ConnectionError, OSError, ValueError) as error:
                raise NeuTtsWorkerError("voice.local_worker_protocol_failed") from error
            finally:
                if not complete:
                    await self._terminate()

    async def cancel(self) -> None:
        """Cancel synthesis by terminating the complete owned worker tree."""

        await self._terminate()

    async def cleanup(self) -> None:
        """Idempotently release the owned worker and drain no content."""

        await self.cancel()

    async def _ensure_started(self) -> asyncio.subprocess.Process:
        async with self._termination_lock:
            process = self._process
            if process is not None and process.returncode is None:
                return process
            await self._terminate_unlocked()
            try:
                load_neutts_asset_bundle(self._data_dir)
                process = await asyncio.wait_for(
                    self._create_process(),
                    timeout=self._startup_timeout_seconds,
                )
                self._process = process
                self._stderr_task = asyncio.create_task(self._discard_stderr(process))
                add_voice_resource_delta(
                    "pdo.voice.local_workers.active",
                    1,
                    {
                        "voice.capability": "tts",
                        "voice.service_id": "neutts.local",
                        "voice.transport": "local_process",
                        "voice.result": "started",
                    },
                )
                self._resource_counted = True
                event = await asyncio.wait_for(
                    self._read_event(process),
                    timeout=self._startup_timeout_seconds,
                )
                if not isinstance(event, NeuTtsReadyEvent):
                    if isinstance(event, NeuTtsFatalEvent):
                        raise NeuTtsWorkerError(event.safe_error_code)
                    raise NeuTtsWorkerError("voice.local_worker_protocol_failed")
                return process
            except TimeoutError as error:
                await self._terminate_unlocked()
                raise NeuTtsWorkerError("voice.local_worker_start_timeout") from error
            except NeuTtsWorkerError:
                await self._terminate_unlocked()
                raise
            except (OSError, ValueError) as error:
                await self._terminate_unlocked()
                raise NeuTtsWorkerError("voice.local_worker_unavailable") from error

    async def _create_process(self) -> asyncio.subprocess.Process:
        env = minimal_neutts_environment(self._data_dir)
        api_root = Path(__file__).resolve().parents[2]
        kwargs: dict[str, Any] = {}
        if platform.system() == "Windows":
            import subprocess

            kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            )
        else:
            kwargs["start_new_session"] = True
        try:
            return await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "app.voice_runtime.neutts_worker",
                cwd=str(api_root),
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_NEUTTS_EVENT_LINE_BYTES + 2,
                **kwargs,
            )
        except OSError as error:
            raise NeuTtsWorkerError("voice.local_worker_start_failed") from error

    @staticmethod
    async def _write_command(
        process: asyncio.subprocess.Process,
        command: NeuTtsSynthesizeCommand,
    ) -> None:
        if process.stdin is None or process.returncode is not None:
            raise NeuTtsWorkerError("voice.local_worker_unavailable")
        payload = json.dumps(command.model_dump(mode="json"), separators=(",", ":")).encode(
            "utf-8"
        ) + b"\n"
        process.stdin.write(payload)
        await process.stdin.drain()

    @staticmethod
    async def _read_event(process: asyncio.subprocess.Process):
        if process.stdout is None:
            raise NeuTtsWorkerError("voice.local_worker_protocol_failed")
        try:
            line = await process.stdout.readline()
        except (ValueError, asyncio.LimitOverrunError) as error:
            raise NeuTtsWorkerError("voice.local_worker_protocol_failed") from error
        if not line or not line.endswith(b"\n"):
            raise NeuTtsWorkerError("voice.local_worker_protocol_failed")
        try:
            return parse_neutts_worker_event(line)
        except ValueError as error:
            raise NeuTtsWorkerError("voice.local_worker_protocol_failed") from error

    @staticmethod
    async def _discard_stderr(process: asyncio.subprocess.Process) -> None:
        if process.stderr is None:
            return
        observed = 0
        while chunk := await process.stderr.read(4096):
            if observed < MAX_NEUTTS_STDERR_BYTES:
                observed += min(len(chunk), MAX_NEUTTS_STDERR_BYTES - observed)

    async def _terminate(self) -> None:
        async with self._termination_lock:
            await self._terminate_unlocked()

    async def _terminate_unlocked(self) -> None:
        process = self._process
        stderr_task = self._stderr_task
        resource_counted = self._resource_counted
        self._process = None
        self._stderr_task = None
        self._resource_counted = False
        if process is not None:
            if process.stdin is not None:
                process.stdin.close()
            if process.returncode is None:
                group_id: int | None = None
                with contextlib.suppress(ProcessLookupError, OSError):
                    if platform.system() == "Windows":
                        killer = await asyncio.create_subprocess_exec(
                            "taskkill",
                            "/PID",
                            str(process.pid),
                            "/T",
                            "/F",
                            stdin=asyncio.subprocess.DEVNULL,
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.DEVNULL,
                        )
                        await killer.wait()
                    else:
                        group_id = os.getpgid(process.pid)
                        os.killpg(group_id, signal.SIGTERM)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(process.wait(), timeout=self._cancel_grace_seconds)
                if group_id is not None and process.returncode is None:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        os.killpg(group_id, signal.SIGKILL)
                elif process.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                if process.returncode is None:
                    with contextlib.suppress(Exception):
                        await process.wait()
        if stderr_task is not None:
            if not stderr_task.done():
                stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await stderr_task
        if resource_counted:
            with contextlib.suppress(Exception):
                add_voice_resource_delta(
                    "pdo.voice.local_workers.active",
                    -1,
                    {
                        "voice.capability": "tts",
                        "voice.service_id": "neutts.local",
                        "voice.transport": "local_process",
                        "voice.result": "stopped",
                    },
                )


class PdoNeuTTSService(TTSService):
    """Pipecat TTS adapter over the finite local-worker supervisor."""

    def __init__(
        self,
        *,
        config: NeuTtsRuntimeConfig,
        data_dir: Path,
        supervisor: NeuTtsWorkerSupervisor | None = None,
    ) -> None:
        if not isinstance(config, NeuTtsRuntimeConfig):
            raise VoiceRuntimeError("The NeuTTS runtime configuration is invalid.")
        super().__init__(sample_rate=config.sample_rate, push_start_frame=True)
        self._config = config
        self._supervisor = supervisor or NeuTtsWorkerSupervisor(
            data_dir=data_dir,
            config=config,
        )

    async def run_tts(
        self,
        text: str,
        context_id: str,
    ) -> AsyncGenerator[Frame | None, None]:
        try:
            first_audio = True
            async for audio in self._supervisor.synthesize(text):
                if first_audio:
                    first_audio = False
                    await self.stop_ttfb_metrics()
                yield TTSAudioRawFrame(
                    audio=audio,
                    sample_rate=self._config.sample_rate,
                    num_channels=self._config.channels,
                    context_id=context_id,
                )
        except asyncio.CancelledError:
            await self._supervisor.cancel()
            raise
        except NeuTtsWorkerError as error:
            yield ErrorFrame(error=error.code, fatal=False)

    async def cancel(self, frame) -> None:
        await self._supervisor.cancel()
        await super().cancel(frame)

    async def cleanup(self) -> None:
        await self._supervisor.cleanup()
        await super().cleanup()


def construct_neutts_tts_service(
    config: NeuTtsRuntimeConfig,
    *,
    data_dir: Path,
) -> PdoNeuTTSService:
    """Construct the one local service without exposing worker launch options."""

    if not isinstance(config, NeuTtsRuntimeConfig) or config.service_id != "neutts.local":
        raise VoiceRuntimeError("The NeuTTS runtime configuration is invalid.")
    return PdoNeuTTSService(config=config, data_dir=data_dir)
