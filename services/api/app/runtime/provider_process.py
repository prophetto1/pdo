"""Async one-child supervisor for the compiled PDO provider runtime."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import platform
import re
import signal
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.provider_observability import (
    add_provider_counter,
    emit_provider_record,
    provider_span,
    record_provider_histogram,
    set_provider_span_result,
)
from app.provider_execution import ProviderEvent, ProviderExecutionError, ProviderProtocolError
from app.runtime.provider_protocol import (
    MAX_PROVIDER_OUTPUT_LINE_BYTES,
    MAX_PROVIDER_STDERR_BYTES,
    ProviderProtocolDecoder,
    contains_secret_output,
)


PROVIDER_INVOCATION_SCHEMA_VERSION = "pdo.provider-invocation.v1"
DEFAULT_PROVIDER_TIMEOUT_SECONDS = 120.0
DEFAULT_CANCEL_GRACE_SECONDS = 2.0
_SAFE_CANCEL_REASON = frozenset(
    {"operator", "disconnect", "timeout", "shutdown", "unsupported_harness_capability"}
)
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
        "WINDIR",
    }
)
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
# Model ids follow the provider-catalog contract (ModelIdSchema): routers use
# "org/model" ids, so allow "/" but reject absolute paths and traversal segments.
_SAFE_MODEL_ID = re.compile(r"^[^\s\\/\x00-\x1f\x7f][^\s\\\x00-\x1f\x7f]{0,255}$")


def _is_safe_model_id(value: str) -> bool:
    if _SAFE_MODEL_ID.fullmatch(value) is None:
        return False
    return not value.startswith("/") and ".." not in value.split("/")


class ProviderProcessError(ProviderExecutionError):
    pass


@dataclass(frozen=True, slots=True, repr=False)
class ProviderProcessRequest:
    invocation_public_id: str
    adapter_id: str
    provider_id: str
    model_id: str
    endpoint_profile_id: str
    api_key: str
    messages: tuple[Mapping[str, str], ...]
    max_output_tokens: int
    temperature: float | None = None
    variant: Mapping[str, object] | None = None
    adapter_hash: str = ""
    connection_kind: str = "api"
    connection_version: int = 0
    runtime_revision: str = ""

    def __repr__(self) -> str:
        return (
            "<ProviderProcessRequest "
            f"invocation_public_id={self.invocation_public_id!r} credential=redacted>"
        )


@dataclass(slots=True)
class ProviderProcessHandle:
    invocation_public_id: str
    process: asyncio.subprocess.Process
    decoder: ProviderProtocolDecoder
    api_key: str = field(repr=False)
    stderr_task: asyncio.Task[bytes]
    adapter_id: str
    provider_id: str
    connection_kind: str
    cancel_reason: str | None = None
    cancel_acknowledged: asyncio.Event = field(default_factory=asyncio.Event)


def minimal_provider_environment(
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key.upper() in _SAFE_ENV_KEYS}
    env.update(
        {
            "NODE_ENV": "production",
            "NO_COLOR": "1",
            "PDO_PROVIDER_RUNTIME_TEST_MODE": "0",
        }
    )
    if extra:
        for key, value in extra.items():
            if key not in {
                "PDO_PROVIDER_RUNTIME_TEST_MODE",
                "PDO_PROVIDER_TEST_BASE_URL",
            } or not isinstance(value, str):
                raise ValueError("provider process environment is not approved")
            env[key] = value
    return env


class ProviderProcessSupervisor:
    """Own one Node process per invocation and no process-global credential."""

    def __init__(
        self,
        *,
        node_executable: str | Path,
        runtime_bundle: str | Path,
        timeout_seconds: float = DEFAULT_PROVIDER_TIMEOUT_SECONDS,
        cancel_grace_seconds: float = DEFAULT_CANCEL_GRACE_SECONDS,
        extra_env: Mapping[str, str] | None = None,
    ) -> None:
        self._node = Path(node_executable).resolve()
        self._bundle = Path(runtime_bundle).resolve()
        if not self._node.is_absolute() or not self._node.is_file():
            raise ValueError("provider Node executable is unavailable")
        if not self._bundle.is_absolute() or not self._bundle.is_file():
            raise ValueError("provider runtime bundle is unavailable")
        if timeout_seconds <= 0 or cancel_grace_seconds <= 0:
            raise ValueError("provider process deadlines must be positive")
        self._timeout_seconds = timeout_seconds
        self._cancel_grace_seconds = cancel_grace_seconds
        self._env = minimal_provider_environment(extra_env)
        self._active: dict[str, ProviderProcessHandle] = {}
        self._lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        return self._node.is_file() and self._bundle.is_file()

    async def stream(
        self,
        request: ProviderProcessRequest,
    ) -> AsyncIterator[ProviderEvent]:
        self._validate_request(request)
        started = time.perf_counter()
        first_text_recorded = False
        result = "failed"
        reason_code: str | None = "provider.runtime_incomplete"
        metric_base = {
            "provider.capability": "llm",
            "provider.provider_id": request.provider_id,
            "provider.transport": "api_process",
        }
        span_attrs = {
            **metric_base,
            "provider.model_id": request.model_id,
            "provider.adapter_id": request.adapter_id,
            "provider.connection_kind": request.connection_kind,
            "provider.connection_revision_present": True,
            "provider.adapter_hash_present": bool(request.adapter_hash),
            "provider.runtime_revision_present": bool(request.runtime_revision),
        }
        process_stream = self._stream_process(request)
        with provider_span("provider.runtime.invoke", span_attrs) as span:
            try:
                async for event in process_stream:
                    if event.type == "text_delta" and not first_text_recorded:
                        first_text_recorded = True
                        record_provider_histogram(
                            "pdo.provider.runtime.ttft_ms",
                            (time.perf_counter() - started) * 1000,
                            {**metric_base, "provider.result": "ok"},
                        )
                    if event.type == "finish":
                        result = event.reason
                        reason_code = None
                    elif event.type == "safe_error":
                        result = "failed"
                        reason_code = event.code
                    elif event.type == "protocol_violation":
                        result = "protocol_error"
                        reason_code = event.code
                        add_provider_counter(
                            "pdo.provider.runtime.protocol_errors",
                            attrs={
                                **metric_base,
                                "provider.result": "protocol_error",
                                "provider.reason_code": event.code,
                            },
                        )
                    yield event
            except asyncio.CancelledError:
                result = "cancelled"
                reason_code = "provider.action_cancelled"
                raise
            except BaseException as error:
                result = "failed"
                reason_code = _safe_runtime_error_class(error)
                raise
            finally:
                try:
                    await process_stream.aclose()
                finally:
                    duration_ms = (time.perf_counter() - started) * 1000
                    terminal_metric_attrs = {
                        **metric_base,
                        "provider.result": result,
                    }
                    if reason_code is not None:
                        terminal_metric_attrs["provider.reason_code"] = reason_code
                    add_provider_counter(
                        "pdo.provider.runtime.invocations",
                        attrs=terminal_metric_attrs,
                    )
                    record_provider_histogram(
                        "pdo.provider.runtime.total_ms",
                        duration_ms,
                        terminal_metric_attrs,
                    )
                    set_provider_span_result(
                        span,
                        result=result,
                        reason_code=reason_code,
                    )
                    terminal_record_attrs = {
                        **span_attrs,
                        "provider.result": result,
                        "provider.duration_ms": round(duration_ms, 3),
                    }
                    if reason_code is not None:
                        terminal_record_attrs["provider.reason_code"] = reason_code
                    emit_provider_record(
                        "provider.runtime.terminal",
                        terminal_record_attrs,
                    )

    async def _stream_process(
        self,
        request: ProviderProcessRequest,
    ) -> AsyncIterator[ProviderEvent]:
        handle = await self._start(request)
        terminal_seen = False
        timed_out = False
        try:
            assert handle.process.stdout is not None
            async with asyncio.timeout(self._timeout_seconds):
                while True:
                    raw = await handle.process.stdout.readline()
                    if not raw:
                        break
                    if len(raw) > MAX_PROVIDER_OUTPUT_LINE_BYTES + 2:
                        raise ProviderProtocolError("provider.protocol.oversized_stream")
                    for event in handle.decoder.accept_bytes(raw):
                        if event.type == "finish" and event.reason == "cancelled":
                            handle.cancel_acknowledged.set()
                        terminal_seen = event.type in {
                            "finish",
                            "safe_error",
                            "protocol_violation",
                        }
                        yield event
                    if terminal_seen:
                        break
        except TimeoutError:
            timed_out = True
            await self.cancel(request.invocation_public_id, "timeout")
            yield handle.decoder.protocol_violation("provider.protocol.invalid_order")
            terminal_seen = True
        except asyncio.CancelledError:
            await self.cancel(request.invocation_public_id, "disconnect")
            raise
        except ProviderProtocolError as error:
            await self._terminate(handle)
            if not handle.decoder.terminal:
                yield handle.decoder.protocol_violation(error.code)
            terminal_seen = True
        finally:
            if not terminal_seen and not timed_out:
                await self._terminate(handle)
            returncode = await self._wait_or_terminate(handle)
            stderr = await self._stderr(handle)
            await self._release(handle)
            if contains_secret_output(stderr.decode("utf-8", errors="replace"), (request.api_key,)):
                stderr = b"<redacted>"
            del stderr
        if not terminal_seen:
            if returncode != 0:
                yield handle.decoder.protocol_violation("provider.protocol.invalid_event")
            else:
                yield handle.decoder.protocol_violation("provider.protocol.invalid_order")

    async def cancel(
        self,
        invocation_public_id: str,
        reason: Literal[
            "operator",
            "disconnect",
            "timeout",
            "shutdown",
            "unsupported_harness_capability",
        ]
        | str,
    ) -> None:
        if reason not in _SAFE_CANCEL_REASON:
            raise ValueError("provider cancellation reason is invalid")
        async with self._lock:
            handle = self._active.get(invocation_public_id)
        if handle is None or handle.process.returncode is not None:
            return
        started = time.perf_counter()
        result = "acknowledged"
        if handle.cancel_reason is None:
            handle.cancel_reason = reason
            frame = {
                "schema_version": PROVIDER_INVOCATION_SCHEMA_VERSION,
                "type": "cancel",
                "invocation_public_id": invocation_public_id,
                "reason": reason,
            }
            try:
                await self._write_frame(handle, frame)
            except (BrokenPipeError, ConnectionResetError):
                pass
        try:
            await asyncio.wait_for(
                handle.cancel_acknowledged.wait(),
                timeout=self._cancel_grace_seconds,
            )
        except TimeoutError:
            result = "terminated"
            await self._terminate(handle)
        record_provider_histogram(
            "pdo.provider.runtime.cancel_ack_ms",
            (time.perf_counter() - started) * 1000,
            {
                "provider.transport": "api_process",
                "provider.result": result,
            },
        )

    async def shutdown(self) -> None:
        async with self._lock:
            handles = tuple(self._active.values())
        await asyncio.gather(
            *(self.cancel(handle.invocation_public_id, "shutdown") for handle in handles),
            return_exceptions=True,
        )
        await asyncio.gather(
            *(self._terminate(handle) for handle in handles),
            return_exceptions=True,
        )

    async def active_invocation_ids(self) -> tuple[str, ...]:
        async with self._lock:
            return tuple(sorted(self._active))

    async def _start(self, request: ProviderProcessRequest) -> ProviderProcessHandle:
        async with self._lock:
            if request.invocation_public_id in self._active:
                raise ProviderProcessError("provider.invocation_already_active")
            creationflags = 0
            kwargs: dict[str, Any] = {}
            if platform.system() == "Windows":
                creationflags = getattr(os, "CREATE_NEW_PROCESS_GROUP", 0) or getattr(
                    __import__("subprocess"), "CREATE_NEW_PROCESS_GROUP", 0
                )
                creationflags |= getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0)
                kwargs["creationflags"] = creationflags
            else:
                kwargs["start_new_session"] = True
            try:
                process = await asyncio.create_subprocess_exec(
                    str(self._node),
                    str(self._bundle),
                    cwd=str(self._bundle.parent),
                    env=dict(self._env),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    limit=MAX_PROVIDER_OUTPUT_LINE_BYTES + 2,
                    **kwargs,
                )
            except OSError as error:
                raise ProviderProcessError("provider.runtime_start_failed") from error
            assert process.stderr is not None
            handle = ProviderProcessHandle(
                invocation_public_id=request.invocation_public_id,
                process=process,
                decoder=ProviderProtocolDecoder(
                    request.invocation_public_id,
                    exact_secrets=(request.api_key,),
                ),
                api_key=request.api_key,
                stderr_task=asyncio.create_task(self._read_bounded_stderr(process.stderr)),
                adapter_id=request.adapter_id,
                provider_id=request.provider_id,
                connection_kind=request.connection_kind,
            )
            self._active[request.invocation_public_id] = handle
        try:
            await self._write_frame(handle, self._bootstrap_frame(request))
            await self._write_frame(handle, self._invoke_frame(request))
        except BaseException:
            await self._terminate(handle)
            await self._release(handle)
            raise
        return handle

    @staticmethod
    def _validate_request(request: ProviderProcessRequest) -> None:
        for value in (
            request.invocation_public_id,
            request.adapter_id,
            request.provider_id,
            request.endpoint_profile_id,
        ):
            if _SAFE_ID.fullmatch(value) is None:
                raise ValueError("provider process identity is invalid")
        if not _is_safe_model_id(request.model_id):
            raise ValueError("provider process model id is invalid")
        if not request.api_key or len(request.api_key) > 16_384:
            raise ValueError("provider process credential is invalid")
        if not request.messages or len(request.messages) > 512:
            raise ValueError("provider process messages are invalid")
        if request.connection_kind != "api" or request.connection_version < 0:
            raise ValueError("provider process connection metadata is invalid")
        if request.adapter_hash and re.fullmatch(r"[a-f0-9]{64}", request.adapter_hash) is None:
            raise ValueError("provider process adapter hash is invalid")

    @staticmethod
    def _bootstrap_frame(request: ProviderProcessRequest) -> dict[str, object]:
        return {
            "schema_version": PROVIDER_INVOCATION_SCHEMA_VERSION,
            "type": "credential_bootstrap",
            "invocation_public_id": request.invocation_public_id,
            "adapter_id": request.adapter_id,
            "provider_id": request.provider_id,
            "model_id": request.model_id,
            "endpoint_profile_id": request.endpoint_profile_id,
            "api_key": request.api_key,
        }

    @staticmethod
    def _invoke_frame(request: ProviderProcessRequest) -> dict[str, object]:
        return {
            "schema_version": PROVIDER_INVOCATION_SCHEMA_VERSION,
            "type": "invoke",
            "invocation_public_id": request.invocation_public_id,
            "messages": [dict(message) for message in request.messages],
            "max_output_tokens": request.max_output_tokens,
            **({"temperature": request.temperature} if request.temperature is not None else {}),
            **({"variant": dict(request.variant)} if request.variant is not None else {}),
        }

    @staticmethod
    async def _write_frame(
        handle: ProviderProcessHandle,
        frame: Mapping[str, object],
    ) -> None:
        stdin = handle.process.stdin
        if stdin is None or stdin.is_closing():
            raise BrokenPipeError("provider process stdin is unavailable")
        payload = json.dumps(frame, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(payload) > MAX_PROVIDER_OUTPUT_LINE_BYTES:
            raise ProviderProcessError("provider.protocol.oversized_frame")
        stdin.write(payload + b"\n")
        await stdin.drain()

    @staticmethod
    async def _read_bounded_stderr(
        stream: asyncio.StreamReader,
    ) -> bytes:
        value = bytearray()
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return bytes(value)
            remaining = MAX_PROVIDER_STDERR_BYTES - len(value)
            if remaining > 0:
                value.extend(chunk[:remaining])

    async def _wait_or_terminate(self, handle: ProviderProcessHandle) -> int:
        try:
            return await asyncio.wait_for(
                handle.process.wait(),
                timeout=self._cancel_grace_seconds,
            )
        except TimeoutError:
            await self._terminate(handle)
            return await handle.process.wait()

    async def _terminate(self, handle: ProviderProcessHandle) -> None:
        process = handle.process
        if process.returncode is not None:
            return
        process_group_id: int | None = None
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
                process_group_id = os.getpgid(process.pid)
                os.killpg(process_group_id, signal.SIGTERM)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), timeout=self._cancel_grace_seconds)
        if process_group_id is not None:
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(process_group_id, signal.SIGKILL)
        elif process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        if process.returncode is None:
            await process.wait()

    @staticmethod
    async def _stderr(handle: ProviderProcessHandle) -> bytes:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            return await handle.stderr_task
        return b""

    async def _release(self, handle: ProviderProcessHandle) -> None:
        async with self._lock:
            if self._active.get(handle.invocation_public_id) is handle:
                self._active.pop(handle.invocation_public_id, None)
        handle.api_key = ""


def _safe_runtime_error_class(error: BaseException) -> str:
    if isinstance(error, ProviderExecutionError):
        return error.code
    if isinstance(error, TimeoutError):
        return "provider.runtime_timeout"
    if isinstance(error, asyncio.CancelledError):
        return "asyncio.cancelled"
    return "provider.runtime_failed"
