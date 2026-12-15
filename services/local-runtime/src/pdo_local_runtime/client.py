"""Event-driven, durable bidirectional client for one exact PDO binding."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

import grpc

from pdo.local_runtime.v1 import control_pb2, control_pb2_grpc
from pdo_local_runtime import frames
from pdo_local_runtime.config import BindingConfig
from pdo_local_runtime.credentials import BindingCredentialStore
from pdo_local_runtime.enrollment import create_channel
from pdo_local_runtime.state import OutboxFrame, RuntimeState, StateError

_RETRYABLE_STATUS_CODES = frozenset(
    {
        grpc.StatusCode.UNAVAILABLE,
        grpc.StatusCode.CANCELLED,
        grpc.StatusCode.DEADLINE_EXCEEDED,
    }
)
_REVOKE_ACK_FLUSH_SECONDS = 1.0


class ClientError(RuntimeError):
    """A stream failure with an operator-safe status category."""

    def __init__(self, code: str, safe_message: str, *, retryable: bool = False) -> None:
        self.code = code
        self.retryable = retryable
        super().__init__(safe_message)


def full_jitter_delay(
    attempt: int,
    *,
    random_uniform: Callable[[float, float], float] = random.uniform,
) -> float:
    if attempt < 0:
        raise ValueError("reconnect attempt must be nonnegative")
    ceiling = min(30.0, 1.0 * (2**attempt))
    return random_uniform(1.0, ceiling) if ceiling > 1.0 else 1.0


async def _default_wait_for(awaitable: Awaitable[Any], *, timeout: float) -> Any:
    return await asyncio.wait_for(awaitable, timeout=timeout)


class BindingStreamClient:
    """Own one credential, channel, stream, and durable cursor set."""

    def __init__(
        self,
        *,
        binding: BindingConfig,
        state: RuntimeState,
        credential_store: BindingCredentialStore,
        runtime_version: str,
        channel_factory: Callable[[BindingConfig], grpc.aio.Channel] | None = None,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        heartbeat_sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        random_uniform: Callable[[float, float], float] = random.uniform,
        stream_wait_for: Callable[..., Awaitable[Any]] = _default_wait_for,
    ) -> None:
        self.binding = binding
        self._state = state
        self._credential_store = credential_store
        self._runtime_version = str(runtime_version)
        self._channel_factory = channel_factory or self._default_channel
        self._sleeper = sleeper
        self._heartbeat_sleeper = heartbeat_sleeper
        self._random_uniform = random_uniform
        self._stream_wait_for = stream_wait_for
        self._stop_event = asyncio.Event()
        self._stopped_event = asyncio.Event()
        self._ready_event = asyncio.Event()
        self._idle_event = asyncio.Event()
        self._outbox_event = asyncio.Event()
        self._ack_progress_event = asyncio.Event()
        self._write_lock = asyncio.Lock()
        self._revoked = False
        self._heartbeat_was_acknowledged = False
        self.negotiated_limits: tuple[int, int, int] | None = None
        self.connection_attempts = 0
        self.is_running = False
        self.terminal_error: ClientError | None = None

    @staticmethod
    def _default_channel(binding: BindingConfig) -> grpc.aio.Channel:
        return create_channel(
            target=binding.grpc_target,
            allow_insecure_loopback=binding.allow_insecure_loopback,
        )

    async def wait_until_ready(self, *, timeout: float) -> None:
        await asyncio.wait_for(self._ready_event.wait(), timeout=timeout)

    async def wait_until_idle(self, *, timeout: float) -> None:
        self._refresh_idle()
        await asyncio.wait_for(self._idle_event.wait(), timeout=timeout)

    async def wait_until_stopped(self, *, timeout: float) -> None:
        await asyncio.wait_for(self._stopped_event.wait(), timeout=timeout)

    def notify_outbox(self) -> None:
        """Wake the live sender after a producer commits through RuntimeState."""

        self._idle_event.clear()
        self._outbox_event.set()

    async def send_committed(self, frame: OutboxFrame) -> None:
        """Accept only a row that is already committed in this binding's outbox."""

        frames.client_frame_from_outbox(frame, binding=self.binding)
        rows = self._state.list_client_outbox(
            self.binding.binding_public_id,
            after_sequence=frame.sequence - 1,
        )
        if not rows or rows[0] != frame:
            raise ClientError(
                "outbox_not_committed",
                "client frame is not present in the durable outbox",
            )
        self.notify_outbox()

    async def stop(self) -> None:
        self._stop_event.set()
        self._outbox_event.set()
        self._ack_progress_event.set()

    async def _await_or_stop(self, awaitable: Awaitable[Any]) -> tuple[bool, Any]:
        operation = asyncio.ensure_future(awaitable)
        stop_waiter = asyncio.create_task(self._stop_event.wait())
        try:
            done, _ = await asyncio.wait(
                {operation, stop_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_waiter in done and self._stop_event.is_set():
                if not operation.done():
                    operation.cancel()
                await asyncio.gather(operation, return_exceptions=True)
                return False, None
            stop_waiter.cancel()
            await asyncio.gather(stop_waiter, return_exceptions=True)
            return True, operation.result()
        finally:
            if not operation.done():
                operation.cancel()
            if not stop_waiter.done():
                stop_waiter.cancel()
            await asyncio.gather(operation, stop_waiter, return_exceptions=True)

    def _refresh_idle(self) -> None:
        pending = self._state.list_client_outbox(
            self.binding.binding_public_id,
            after_sequence=0,
        )
        if pending:
            self._idle_event.clear()
        else:
            self._idle_event.set()

    async def _write_committed(
        self,
        call: grpc.aio.StreamStreamCall,
        row: OutboxFrame,
    ) -> None:
        frame = frames.client_frame_from_outbox(row, binding=self.binding)
        async with self._write_lock:
            await self._write_transport(call, frame)

    @staticmethod
    async def _write_transport(
        call: grpc.aio.StreamStreamCall,
        frame: control_pb2.ClientFrame,
    ) -> None:
        try:
            await call.write(frame)
        except asyncio.InvalidStateError:
            raise ClientError(
                "stream_write_closed",
                "local runtime stream closed during transport write",
                retryable=True,
            ) from None
        except grpc.RpcError:
            if call.done():
                raise ClientError(
                    "stream_write_closed",
                    "local runtime stream closed during transport write",
                    retryable=True,
                ) from None
            raise

    async def _sender(
        self,
        call: grpc.aio.StreamStreamCall,
        *,
        after_sequence: int,
    ) -> None:
        highest_sent = after_sequence
        while not self._stop_event.is_set():
            self._outbox_event.clear()
            rows = self._state.list_client_outbox(
                self.binding.binding_public_id,
                after_sequence=highest_sent,
            )
            for row in rows:
                await self._write_committed(call, row)
                highest_sent = row.sequence
            if self._stop_event.is_set():
                return
            await self._outbox_event.wait()

    async def _heartbeat(self) -> None:
        while not self._stop_event.is_set():
            await self._heartbeat_sleeper(float(frames.HEARTBEAT_INTERVAL_SECONDS))
            if self._stop_event.is_set():
                return
            row = frames.enqueue_heartbeat(state=self._state, binding=self.binding)
            await self.send_committed(row)

    async def _read_frame(
        self,
        call: grpc.aio.StreamStreamCall,
    ) -> control_pb2.ServerFrame:
        try:
            received = await self._stream_wait_for(
                call.read(),
                timeout=float(frames.STALE_AFTER_SECONDS),
            )
        except TimeoutError:
            raise ClientError(
                "stale_stream",
                "local runtime stream became stale",
                retryable=True,
            ) from None
        if received is grpc.aio.EOF:
            raise ClientError(
                "stream_closed",
                "local runtime stream closed",
                retryable=True,
            )
        if not isinstance(received, control_pb2.ServerFrame):
            raise ClientError("invalid_server_frame", "server frame is invalid")
        return received

    async def _receiver(self, call: grpc.aio.StreamStreamCall) -> None:
        while not self._stop_event.is_set():
            frame = await self._read_frame(call)
            payload = frame.WhichOneof("payload")
            acknowledged_heartbeat = False
            if payload == "acknowledgement":
                acknowledgement = frame.acknowledgement
                acknowledged_sequence = int(acknowledgement.acknowledged_sequence)
                if acknowledged_sequence > 0:
                    rows = self._state.list_client_outbox(
                        self.binding.binding_public_id,
                        after_sequence=acknowledged_sequence - 1,
                    )
                    acknowledged_heartbeat = bool(
                        rows
                        and rows[0].frame_kind == "heartbeat"
                        and rows[0].sequence == acknowledged_sequence
                        and rows[0].message_id == acknowledgement.acknowledged_message_id
                    )
            try:
                committed = frames.process_server_frame(
                    state=self._state,
                    binding=self.binding,
                    frame=frame,
                    runtime_version=self._runtime_version,
                )
            except frames.FrameError as error:
                raise ClientError(error.code, str(error)) from None
            for row in committed:
                await self.send_committed(row)
            if payload == "acknowledgement":
                if acknowledged_heartbeat:
                    self._heartbeat_was_acknowledged = True
                self._ack_progress_event.set()
                self._refresh_idle()
            if payload == "revoke_notice":
                try:
                    await asyncio.wait_for(
                        self._flush_rows(call, committed),
                        timeout=_REVOKE_ACK_FLUSH_SECONDS,
                    )
                except (TimeoutError, grpc.RpcError, asyncio.InvalidStateError):
                    pass
                try:
                    self._credential_store.delete(self.binding.binding_public_id)
                except Exception:  # noqa: BLE001 - backend detail must not cross the safe boundary
                    raise ClientError(
                        "credential_delete_failed",
                        "revoked binding credential could not be removed",
                    ) from None
                self._revoked = True
                self.notify_outbox()
                raise ClientError("binding_revoked", "local runtime binding is revoked")

    async def _flush_rows(
        self,
        call: grpc.aio.StreamStreamCall,
        rows: tuple[OutboxFrame, ...],
    ) -> None:
        for row in rows:
            await self._write_committed(call, row)

    async def _final_outbox_attempt(self, call: grpc.aio.StreamStreamCall) -> None:
        rows = self._state.list_client_outbox(
            self.binding.binding_public_id,
            after_sequence=0,
        )
        for row in rows:
            try:
                await self._write_committed(call, row)
            except (grpc.RpcError, asyncio.InvalidStateError):
                return
        with suppress(grpc.RpcError, asyncio.InvalidStateError):
            await call.done_writing()

    def _reconcile_server_cursor(self, server_sequence: int) -> int:
        next_sequence, local_acknowledged, _ = self._state.binding_cursors(
            self.binding.binding_public_id
        )
        if server_sequence < local_acknowledged:
            raise ClientError(
                "cursor_regression",
                "server client cursor regressed",
            )
        if server_sequence > local_acknowledged:
            if server_sequence >= next_sequence:
                raise ClientError(
                    "invalid_cursor",
                    "server client cursor cannot be reconciled",
                )
            known_rows = self._state.list_client_outbox(
                self.binding.binding_public_id,
                after_sequence=local_acknowledged,
            )
            expected = list(range(local_acknowledged + 1, server_sequence + 1))
            observed = [row.sequence for row in known_rows[: len(expected)]]
            if observed != expected:
                raise ClientError(
                    "invalid_cursor",
                    "server client cursor cannot be reconciled",
                )
            try:
                self._state.acknowledge_client_sequence(
                    self.binding.binding_public_id,
                    server_sequence,
                )
            except StateError:
                raise ClientError(
                    "invalid_cursor",
                    "server client cursor cannot be reconciled",
                ) from None
        return server_sequence

    async def _run_connection(self) -> None:
        credential = self._credential_store.get(self.binding.binding_public_id)
        if credential is None:
            raise ClientError(
                "missing_credential",
                "active local binding has no safe credential",
            )
        channel = self._channel_factory(self.binding)
        call: grpc.aio.StreamStreamCall | None = None
        tasks: set[asyncio.Task[Any]] = set()
        authorization = f"Bearer {credential}"
        try:
            stub = control_pb2_grpc.LocalRuntimeControlServiceStub(channel)
            call = stub.Connect(metadata=(("authorization", authorization),))
            credential = ""
            authorization = ""
            connected, _ = await self._await_or_stop(call.wait_for_connection())
            if not connected:
                return
            next_sequence, _, server_cursor = self._state.binding_cursors(
                self.binding.binding_public_id
            )
            hello = frames.client_hello_frame(
                binding=self.binding,
                last_acked_server_sequence=server_cursor,
                next_client_sequence=next_sequence,
            )
            hello_written, _ = await self._await_or_stop(self._write_transport(call, hello))
            if not hello_written:
                return
            await asyncio.sleep(0)
            hello_received, server_hello_frame = await self._await_or_stop(
                self._read_frame(call)
            )
            if not hello_received:
                return
            try:
                server_hello = frames.validate_server_hello(
                    server_hello_frame,
                    binding=self.binding,
                )
            except frames.FrameError as error:
                raise ClientError(error.code, str(error)) from None
            accepted_client_cursor = self._reconcile_server_cursor(
                server_hello.last_accepted_client_sequence
            )
            self.negotiated_limits = (
                server_hello.heartbeat_interval_seconds,
                server_hello.stale_after_seconds,
                server_hello.maximum_frame_bytes,
            )
            self._ready_event.set()
            self._refresh_idle()

            sender = asyncio.create_task(
                self._sender(call, after_sequence=accepted_client_cursor)
            )
            receiver = asyncio.create_task(self._receiver(call))
            heartbeat = asyncio.create_task(self._heartbeat())
            stop_waiter = asyncio.create_task(self._stop_event.wait())
            tasks = {sender, receiver, heartbeat, stop_waiter}
            done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if stop_waiter in done and self._stop_event.is_set():
                await self._final_outbox_attempt(call)
                return
            for task in done:
                if task is stop_waiter:
                    continue
                error = task.exception()
                if error is not None:
                    raise error
            raise ClientError(
                "stream_closed",
                "local runtime stream closed",
                retryable=True,
            )
        finally:
            credential = ""
            authorization = ""
            if call is not None:
                call.cancel()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await channel.close()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    def _rpc_error(error: grpc.RpcError, *, stopping: bool) -> ClientError:
        status = error.code()
        if status in _RETRYABLE_STATUS_CODES and not (
            status is grpc.StatusCode.CANCELLED and stopping
        ):
            return ClientError(
                "transport_unavailable",
                "local runtime transport is unavailable",
                retryable=True,
            )
        category = status.name.casefold() if status is not None else "rpc_failure"
        return ClientError(
            f"grpc_{category}",
            f"local runtime stream stopped with safe status {category}",
        )

    async def run_until_stopped(self) -> None:
        if self.is_running:
            raise ClientError("already_running", "binding stream is already running")
        self.is_running = True
        self._stopped_event.clear()
        reconnect_attempt = 0
        try:
            while not self._stop_event.is_set() and not self._revoked:
                self.connection_attempts += 1
                self._heartbeat_was_acknowledged = False
                try:
                    await self._run_connection()
                    if self._stop_event.is_set() or self._revoked:
                        return
                    error = ClientError(
                        "stream_closed",
                        "local runtime stream closed",
                        retryable=True,
                    )
                except grpc.RpcError as rpc_error:
                    error = self._rpc_error(
                        rpc_error,
                        stopping=self._stop_event.is_set(),
                    )
                except ClientError as client_error:
                    error = client_error
                except Exception:  # noqa: BLE001 - unexpected detail must stay operator-safe
                    error = ClientError(
                        "internal_client_error",
                        "local runtime stream stopped safely",
                    )
                if self._stop_event.is_set() or self._revoked:
                    return
                if not error.retryable:
                    self.terminal_error = error
                    return
                if self._heartbeat_was_acknowledged:
                    reconnect_attempt = 0
                delay = full_jitter_delay(
                    reconnect_attempt,
                    random_uniform=self._random_uniform,
                )
                reconnect_attempt += 1
                slept, _ = await self._await_or_stop(self._sleeper(delay))
                if not slept:
                    return
        finally:
            self.is_running = False
            self._stopped_event.set()
