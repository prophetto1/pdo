from __future__ import annotations

import asyncio
import importlib
import urllib.request
from pathlib import Path

import grpc
import pytest
from fake_gateway import (
    BINDING_A,
    CREDENTIAL_A,
    INSTALLATION_ID,
    ORGANIZATION_ID,
    PROJECT_A,
    FakeGateway,
    utc_timestamp,
)

from pdo.local_runtime.v1 import common_pb2, control_pb2
from pdo_local_runtime.config import BindingConfig
from pdo_local_runtime.state import RuntimeState


class _CredentialStore:
    def __init__(self) -> None:
        self.value = CREDENTIAL_A

    def set(self, _binding_public_id: str, credential: str) -> str:
        self.value = credential
        return f"binding:{BINDING_A}"

    def get(self, _binding_public_id: str) -> str | None:
        return self.value

    def delete(self, _binding_public_id: str) -> None:
        self.value = None


def _client_module():
    return importlib.import_module("pdo_local_runtime.client")


def _frames_module():
    return importlib.import_module("pdo_local_runtime.frames")


def _binding(target: str) -> BindingConfig:
    return BindingConfig(
        binding_public_id=BINDING_A,
        organization_public_id=ORGANIZATION_ID,
        project_public_id=PROJECT_A,
        installation_id=INSTALLATION_ID,
        grpc_target=target,
        protocol_version=1,
        allow_insecure_loopback=True,
        credential_account=f"binding:{BINDING_A}",
    )


async def _stop(client, task: asyncio.Task) -> None:
    await client.stop()
    await asyncio.wait_for(task, timeout=5.0)


def test_full_jitter_is_injected_and_bounded_between_one_and_thirty_seconds() -> None:
    client_module = _client_module()
    bounds: list[tuple[float, float]] = []

    def choose_upper(low: float, high: float) -> float:
        bounds.append((low, high))
        return high

    delays = [
        client_module.full_jitter_delay(attempt, random_uniform=choose_upper)
        for attempt in range(8)
    ]

    assert delays == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]
    assert bounds == [
        (1.0, 2.0),
        (1.0, 4.0),
        (1.0, 8.0),
        (1.0, 16.0),
        (1.0, 30.0),
        (1.0, 30.0),
        (1.0, 30.0),
    ]


@pytest.mark.asyncio
async def test_reconnect_reacts_to_stream_loss_without_remote_status_polling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client_module = _client_module()
    credentials = _CredentialStore()
    delays: list[float] = []

    async def record_delay(seconds: float) -> None:
        delays.append(seconds)
        await asyncio.sleep(0)

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: pytest.fail("reconnect polled an HTTP status endpoint"),
    )
    async with FakeGateway() as gateway:
        gateway.abort_connect_attempts = 3
        binding = _binding(gateway.target)
        state = RuntimeState(tmp_path / "state.sqlite3")
        state.add_binding(binding)
        client = client_module.BindingStreamClient(
            binding=binding,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=record_delay,
            random_uniform=lambda low, high: high,
        )
        task = asyncio.create_task(client.run_until_stopped())
        await gateway.wait_for_connections(4)
        await client.wait_until_ready(timeout=5.0)

        assert delays[:3] == [1.0, 2.0, 4.0]
        assert all(1.0 <= delay <= 30.0 for delay in delays)
        await _stop(client, task)


@pytest.mark.asyncio
async def test_heartbeat_is_durably_enqueued_on_the_locked_twenty_second_interval(
    tmp_path: Path,
) -> None:
    client_module = _client_module()
    credentials = _CredentialStore()
    heartbeat_released = False
    blocked = asyncio.Event()
    sleep_calls: list[float] = []

    async def controlled_sleep(seconds: float) -> None:
        nonlocal heartbeat_released
        sleep_calls.append(seconds)
        if seconds == 20.0 and not heartbeat_released:
            heartbeat_released = True
            await asyncio.sleep(0)
            return
        await blocked.wait()

    async with FakeGateway() as gateway:
        binding = _binding(gateway.target)
        state = RuntimeState(tmp_path / "state.sqlite3")
        state.add_binding(binding)
        client = client_module.BindingStreamClient(
            binding=binding,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            heartbeat_sleeper=controlled_sleep,
        )
        task = asyncio.create_task(client.run_until_stopped())
        await gateway.wait_for_client_payload("heartbeat")

        heartbeat = next(
            frame
            for frame in gateway.received_frames
            if frame.WhichOneof("payload") == "heartbeat"
        )
        assert 20.0 in sleep_calls
        assert heartbeat.metadata.sequence > 0
        assert heartbeat.metadata.message_id
        await _stop(client, task)


@pytest.mark.asyncio
async def test_stale_stream_timeout_uses_sixty_seconds_and_reconnects(
    tmp_path: Path,
) -> None:
    client_module = _client_module()
    credentials = _CredentialStore()
    timeouts: list[float] = []
    injected_timeout = False

    async with FakeGateway() as gateway:
        gateway.omit_server_hello_attempts = 1

        async def stream_wait_for(awaitable, *, timeout: float):
            nonlocal injected_timeout
            timeouts.append(timeout)
            if not injected_timeout:
                injected_timeout = True
                # Let the server receive the first hello before cancelling its stream.
                try:
                    await gateway.wait_for_connections(1)
                finally:
                    close = getattr(awaitable, "close", None)
                    if close is not None:
                        close()
                raise TimeoutError
            return await asyncio.wait_for(awaitable, timeout=5.0)

        binding = _binding(gateway.target)
        state = RuntimeState(tmp_path / "state.sqlite3")
        state.add_binding(binding)
        client = client_module.BindingStreamClient(
            binding=binding,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=lambda _seconds: asyncio.sleep(0),
            stream_wait_for=stream_wait_for,
        )
        task = asyncio.create_task(client.run_until_stopped())
        try:
            await gateway.wait_for_connections(2)
            await client.wait_until_ready(timeout=5.0)
            assert timeouts[0] == 60.0
            assert client.connection_attempts >= 2
        finally:
            await _stop(client, task)


@pytest.mark.asyncio
async def test_gateway_deadline_exceeded_stale_close_reconnects(
    tmp_path: Path,
) -> None:
    client_module = _client_module()
    credentials = _CredentialStore()

    async with FakeGateway() as gateway:
        binding = _binding(gateway.target)
        state = RuntimeState(tmp_path / "state.sqlite3")
        state.add_binding(binding)
        client = client_module.BindingStreamClient(
            binding=binding,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=lambda _seconds: asyncio.sleep(0),
        )
        task = asyncio.create_task(client.run_until_stopped())
        await gateway.wait_for_connections(1)
        await client.wait_until_ready(timeout=5.0)
        await gateway.abort_binding(BINDING_A, grpc.StatusCode.DEADLINE_EXCEEDED)
        try:
            await gateway.wait_for_connections(2, timeout=1.0)
            reconnected = True
        except TimeoutError:
            reconnected = False
        finally:
            await _stop(client, task)

    assert reconnected
    assert client.terminal_error is None


@pytest.mark.asyncio
async def test_backoff_resets_only_after_exact_heartbeat_acknowledgement(
    tmp_path: Path,
) -> None:
    client_module = _client_module()
    credentials = _CredentialStore()
    delays: list[float] = []
    release_heartbeat = asyncio.Event()
    block_more_heartbeats = asyncio.Event()
    heartbeat_released = False

    async def record_delay(seconds: float) -> None:
        delays.append(seconds)
        await asyncio.sleep(0)

    async def controlled_heartbeat(_seconds: float) -> None:
        nonlocal heartbeat_released
        if not heartbeat_released:
            await release_heartbeat.wait()
            heartbeat_released = True
            return
        await block_more_heartbeats.wait()

    async with FakeGateway() as gateway:
        binding = _binding(gateway.target)
        state = RuntimeState(tmp_path / "state.sqlite3")
        state.add_binding(binding)
        client = client_module.BindingStreamClient(
            binding=binding,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=record_delay,
            heartbeat_sleeper=controlled_heartbeat,
            random_uniform=lambda _low, high: high,
        )
        task = asyncio.create_task(client.run_until_stopped())
        try:
            await client.wait_until_ready(timeout=5.0)
            await gateway.abort_binding(BINDING_A, grpc.StatusCode.UNAVAILABLE)

            await gateway.wait_for_connections(2)
            event_row = _frames_module().enqueue_runtime_event(
                state=state,
                binding=binding,
                kind=control_pb2.RUNTIME_EVENT_KIND_STARTED,
                safe_detail="non-heartbeat acknowledgement must not reset backoff",
            )
            await client.send_committed(event_row)
            await gateway.wait_for_client_payload("runtime_event")
            await client.wait_until_idle(timeout=5.0)
            runtime_event = next(
                frame
                for frame in gateway.connections[1].received
                if frame.WhichOneof("payload") == "runtime_event"
            )
            assert runtime_event.metadata.sequence == 1
            await gateway.abort_binding(BINDING_A, grpc.StatusCode.UNAVAILABLE)

            await gateway.wait_for_connections(3)
            release_heartbeat.set()
            await gateway.wait_for_client_payload("heartbeat")
            await client.wait_until_idle(timeout=5.0)
            heartbeat = next(
                frame
                for frame in gateway.connections[2].received
                if frame.WhichOneof("payload") == "heartbeat"
            )
            assert heartbeat.metadata.sequence == 2
            assert heartbeat.metadata.message_id != runtime_event.metadata.message_id
            await gateway.abort_binding(BINDING_A, grpc.StatusCode.UNAVAILABLE)
            await gateway.wait_for_connections(4)
        finally:
            await _stop(client, task)

    assert delays[:3] == [1.0, 2.0, 1.0]


@pytest.mark.asyncio
async def test_stop_interrupts_blocked_reconnect_sleep(tmp_path: Path) -> None:
    client_module = _client_module()
    credentials = _CredentialStore()
    sleep_started = asyncio.Event()
    release_sleep = asyncio.Event()

    async def blocked_sleep(_seconds: float) -> None:
        sleep_started.set()
        await release_sleep.wait()

    async with FakeGateway() as gateway:
        gateway.abort_connect_attempts = 1
        binding = _binding(gateway.target)
        state = RuntimeState(tmp_path / "state.sqlite3")
        state.add_binding(binding)
        client = client_module.BindingStreamClient(
            binding=binding,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=blocked_sleep,
        )
        task = asyncio.create_task(client.run_until_stopped())
        await asyncio.wait_for(sleep_started.wait(), timeout=5.0)
        await client.stop()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=0.25)
            stopped_within_allowance = True
        except TimeoutError:
            stopped_within_allowance = False
        finally:
            release_sleep.set()
            await asyncio.wait_for(task, timeout=5.0)

    assert stopped_within_allowance


@pytest.mark.asyncio
async def test_stop_interrupts_pending_connection_establishment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client_module = _client_module()
    credentials = _CredentialStore()

    class _PendingCall:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.released = asyncio.Event()

        async def wait_for_connection(self) -> None:
            self.started.set()
            await self.released.wait()
            raise RuntimeError("safe injected connection stop")

        def cancel(self) -> bool:
            self.released.set()
            return True

    class _Channel:
        async def close(self) -> None:
            return None

    call = _PendingCall()

    class _Stub:
        @staticmethod
        def Connect(*, metadata):
            assert metadata
            return call

    monkeypatch.setattr(
        client_module.control_pb2_grpc,
        "LocalRuntimeControlServiceStub",
        lambda _channel: _Stub(),
    )
    binding = _binding("127.0.0.1:7110")
    state = RuntimeState(tmp_path / "state.sqlite3")
    state.add_binding(binding)
    client = client_module.BindingStreamClient(
        binding=binding,
        state=state,
        credential_store=credentials,
        runtime_version="0.1.0",
        channel_factory=lambda _binding: _Channel(),
    )
    task = asyncio.create_task(client.run_until_stopped())
    await asyncio.wait_for(call.started.wait(), timeout=5.0)
    await client.stop()
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=0.25)
        stopped_within_allowance = True
    except TimeoutError:
        stopped_within_allowance = False
    finally:
        call.cancel()
        await asyncio.wait_for(task, timeout=5.0)

    assert stopped_within_allowance


@pytest.mark.asyncio
async def test_restart_reuses_durable_outbox_and_server_receipt_cursor(tmp_path: Path) -> None:
    client_module = _client_module()
    frames = _frames_module()
    credentials = _CredentialStore()
    database_path = tmp_path / "state.sqlite3"

    async with FakeGateway() as gateway:
        binding = _binding(gateway.target)
        initial = RuntimeState(database_path)
        initial.add_binding(binding)
        runtime_event = frames.enqueue_runtime_event(
            state=initial,
            binding=binding,
            kind=control_pb2.RUNTIME_EVENT_KIND_STATE_RECOVERED,
            safe_detail="state recovered after restart",
        )
        diagnostic = control_pb2.ServerFrame(
            metadata=common_pb2.FrameMetadata(
                binding_id=BINDING_A,
                message_id="33333333-3333-4333-8333-333333333333",
                sequence=1,
                sent_at=utc_timestamp(),
            ),
            diagnostic_request=control_pb2.DiagnosticRequest(
                request_id="44444444-4444-4444-8444-444444444444",
                echo_payload=b"restart-echo",
            ),
        )
        frames.process_server_frame(
            state=initial,
            binding=binding,
            frame=diagnostic,
            runtime_version="0.1.0",
        )
        initial.close()

        restarted = RuntimeState(database_path)
        assert restarted.binding_cursors(BINDING_A) == (4, 0, 1)
        assert len(restarted.list_client_outbox(BINDING_A, 0)) == 3
        client = client_module.BindingStreamClient(
            binding=binding,
            state=restarted,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=lambda _seconds: asyncio.sleep(0),
        )
        task = asyncio.create_task(client.run_until_stopped())
        await gateway.wait_for_connections(1)
        await client.wait_until_idle(timeout=5.0)

        hello = gateway.connections[0].hello.hello
        assert hello.last_acked_server_sequence == 1
        assert hello.next_client_sequence == 4
        assert any(
            frame.metadata.message_id == runtime_event.message_id
            for frame in gateway.received_frames
        )
        assert restarted.list_client_outbox(BINDING_A, 0) == ()
        await _stop(client, task)
