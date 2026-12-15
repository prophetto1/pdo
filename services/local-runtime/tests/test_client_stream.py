from __future__ import annotations

import asyncio
import importlib
import inspect
from pathlib import Path

import grpc
import pytest
from fake_gateway import (
    BINDING_A,
    BINDING_B,
    CREDENTIAL_A,
    CREDENTIAL_B,
    FOUNDATION_CAPABILITIES,
    INSTALLATION_ID,
    ORGANIZATION_ID,
    PROJECT_A,
    PROJECT_B,
    FakeGateway,
)

from pdo.local_runtime.v1 import control_pb2
from pdo_local_runtime.config import BindingConfig
from pdo_local_runtime.state import OutboxFrame, RuntimeState


class _MemoryCredentialStore:
    def __init__(self) -> None:
        self.values = {BINDING_A: CREDENTIAL_A, BINDING_B: CREDENTIAL_B}
        self.reads: list[str] = []
        self.deletes: list[str] = []
        self.deleted = asyncio.Event()

    def set(self, binding_public_id: str, credential: str) -> str:
        self.values[binding_public_id] = credential
        return f"binding:{binding_public_id}"

    def get(self, binding_public_id: str) -> str | None:
        self.reads.append(binding_public_id)
        return self.values.get(binding_public_id)

    def delete(self, binding_public_id: str) -> None:
        self.deletes.append(binding_public_id)
        self.values.pop(binding_public_id, None)
        self.deleted.set()


def _client_module():
    return importlib.import_module("pdo_local_runtime.client")


def _frames_module():
    return importlib.import_module("pdo_local_runtime.frames")


def _binding(
    target: str,
    *,
    binding_id: str = BINDING_A,
    project_id: str = PROJECT_A,
) -> BindingConfig:
    return BindingConfig(
        binding_public_id=binding_id,
        organization_public_id=ORGANIZATION_ID,
        project_public_id=project_id,
        installation_id=INSTALLATION_ID,
        grpc_target=target,
        protocol_version=1,
        allow_insecure_loopback=True,
        credential_account=f"binding:{binding_id}",
    )


async def _no_delay(_seconds: float) -> None:
    await asyncio.sleep(0)


async def _stop_client(client, task: asyncio.Task) -> None:
    await client.stop()
    await asyncio.wait_for(task, timeout=5.0)


@pytest.mark.asyncio
async def test_first_frames_are_hello_and_locked_limits_are_negotiated(tmp_path: Path) -> None:
    client_module = _client_module()
    credentials = _MemoryCredentialStore()

    async with FakeGateway() as gateway:
        binding = _binding(gateway.target)
        state = RuntimeState(tmp_path / "state.sqlite3")
        state.add_binding(binding)
        client = client_module.BindingStreamClient(
            binding=binding,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=_no_delay,
        )
        task = asyncio.create_task(client.run_until_stopped())
        await gateway.wait_for_connections(1)
        await client.wait_until_ready(timeout=5.0)

        connection = gateway.connections[0]
        hello = connection.hello
        assert hello.WhichOneof("payload") == "hello"
        assert hello.hello.protocol_version == 1
        assert hello.hello.binding_id == BINDING_A
        assert hello.hello.installation_id == str(INSTALLATION_ID)
        assert hello.hello.last_acked_server_sequence == 0
        assert hello.hello.next_client_sequence == 1
        assert tuple(hello.hello.capabilities) == FOUNDATION_CAPABILITIES
        assert gateway.sent_frames[0].WhichOneof("payload") == "hello"
        assert client.negotiated_limits == (20, 60, 1_048_576)
        await _stop_client(client, task)


@pytest.mark.asyncio
async def test_each_binding_opens_its_own_channel_and_metadata_credential(
    tmp_path: Path,
) -> None:
    client_module = _client_module()
    credentials = _MemoryCredentialStore()
    opened: list[tuple[str, str, grpc.aio.Channel]] = []

    async with FakeGateway() as gateway:
        state = RuntimeState(tmp_path / "state.sqlite3")
        binding_a = _binding(gateway.target)
        binding_b = _binding(gateway.target, binding_id=BINDING_B, project_id=PROJECT_B)
        state.add_binding(binding_a)
        state.add_binding(binding_b)

        def channel_factory(binding: BindingConfig):
            channel = grpc.aio.insecure_channel(binding.grpc_target)
            opened.append((binding.binding_public_id, binding.grpc_target, channel))
            return channel

        client_a = client_module.BindingStreamClient(
            binding=binding_a,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            channel_factory=channel_factory,
            sleeper=_no_delay,
        )
        client_b = client_module.BindingStreamClient(
            binding=binding_b,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            channel_factory=channel_factory,
            sleeper=_no_delay,
        )
        task_a = asyncio.create_task(client_a.run_until_stopped())
        task_b = asyncio.create_task(client_b.run_until_stopped())
        await gateway.wait_for_connections(2)

        by_binding = {connection.binding_id: connection for connection in gateway.connections}
        assert by_binding[BINDING_A].authorization == f"Bearer {CREDENTIAL_A}"
        assert by_binding[BINDING_B].authorization == f"Bearer {CREDENTIAL_B}"
        assert {item[0] for item in opened} == {BINDING_A, BINDING_B}
        assert len({id(item[2]) for item in opened}) == 2
        assert credentials.reads.count(BINDING_A) == 1
        assert credentials.reads.count(BINDING_B) == 1
        await asyncio.gather(client_a.stop(), client_b.stop())
        await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=5.0)


def test_transport_send_boundary_accepts_only_committed_outbox_frames() -> None:
    client_module = _client_module()
    parameter = inspect.signature(
        client_module.BindingStreamClient.send_committed
    ).parameters["frame"]

    assert parameter.annotation in {OutboxFrame, "OutboxFrame"}
    assert control_pb2.ClientFrame not in {parameter.annotation, str(parameter.annotation)}


@pytest.mark.asyncio
async def test_loss_before_ack_replays_same_identity_and_deletes_only_after_ack(
    tmp_path: Path,
) -> None:
    client_module = _client_module()
    frames = _frames_module()
    credentials = _MemoryCredentialStore()

    async with FakeGateway() as gateway:
        binding = _binding(gateway.target)
        state = RuntimeState(tmp_path / "state.sqlite3")
        state.add_binding(binding)
        committed = frames.enqueue_runtime_event(
            state=state,
            binding=binding,
            kind=control_pb2.RUNTIME_EVENT_KIND_STARTED,
            safe_detail="durable before transport",
        )
        assert state.list_client_outbox(BINDING_A, 0) == (committed,)
        gateway.disconnect_before_client_ack(BINDING_A, committed.sequence)
        client = client_module.BindingStreamClient(
            binding=binding,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=_no_delay,
            random_uniform=lambda low, _high: low,
        )
        task = asyncio.create_task(client.run_until_stopped())
        await gateway.wait_for_client_payload("runtime_event", count=2)
        await client.wait_until_idle(timeout=5.0)

        deliveries = [
            frame
            for frame in gateway.received_frames
            if frame.WhichOneof("payload") == "runtime_event"
        ]
        assert len(deliveries) == 2
        assert {
            (frame.metadata.message_id, frame.metadata.sequence) for frame in deliveries
        } == {(committed.message_id, committed.sequence)}
        assert gateway.client_effect_counts[(BINDING_A, committed.message_id)] == 1
        assert state.list_client_outbox(BINDING_A, 0) == ()
        assert state.binding_cursors(BINDING_A)[1] == committed.sequence
        await _stop_client(client, task)


@pytest.mark.asyncio
async def test_replayed_diagnostic_has_one_effect_and_durable_ack_and_result(
    tmp_path: Path,
) -> None:
    client_module = _client_module()
    credentials = _MemoryCredentialStore()

    async with FakeGateway() as gateway:
        binding = _binding(gateway.target)
        state = RuntimeState(tmp_path / "state.sqlite3")
        state.add_binding(binding)
        client = client_module.BindingStreamClient(
            binding=binding,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=_no_delay,
            random_uniform=lambda low, _high: low,
        )
        task = asyncio.create_task(client.run_until_stopped())
        await gateway.wait_for_connections(1)
        gateway.disconnect_after_server_delivery(BINDING_A, 1)
        diagnostic = await gateway.queue_diagnostic(
            BINDING_A,
            request_id="22222222-2222-4222-8222-222222222222",
            echo_payload=b"replay-safe-echo",
        )
        await gateway.wait_for_connections(2)
        await gateway.wait_for_client_payload("diagnostic_result")
        await gateway.wait_for_client_payload("acknowledgement")
        await client.wait_until_idle(timeout=5.0)

        deliveries = [
            frame
            for frame in gateway.sent_frames
            if frame.HasField("metadata")
            and frame.metadata.message_id == diagnostic.metadata.message_id
        ]
        assert len(deliveries) == 2
        assert len(gateway.diagnostic_results) == 1
        assert gateway.diagnostic_results[0].echo_payload == b"replay-safe-echo"
        assert state.binding_cursors(BINDING_A)[2] == 1
        assert state.list_client_outbox(BINDING_A, 0) == ()
        await _stop_client(client, task)


@pytest.mark.asyncio
async def test_revocation_deletes_only_its_credential_and_leaves_other_channel_running(
    tmp_path: Path,
) -> None:
    client_module = _client_module()
    credentials = _MemoryCredentialStore()

    async with FakeGateway() as gateway:
        state = RuntimeState(tmp_path / "state.sqlite3")
        binding_a = _binding(gateway.target)
        binding_b = _binding(gateway.target, binding_id=BINDING_B, project_id=PROJECT_B)
        state.add_binding(binding_a)
        state.add_binding(binding_b)
        client_a = client_module.BindingStreamClient(
            binding=binding_a,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=_no_delay,
        )
        client_b = client_module.BindingStreamClient(
            binding=binding_b,
            state=state,
            credential_store=credentials,
            runtime_version="0.1.0",
            sleeper=_no_delay,
        )
        task_a = asyncio.create_task(client_a.run_until_stopped())
        task_b = asyncio.create_task(client_b.run_until_stopped())
        await gateway.wait_for_connections(2)
        await gateway.queue_revoke(BINDING_A)
        await asyncio.wait_for(credentials.deleted.wait(), timeout=5.0)
        await client_a.wait_until_stopped(timeout=5.0)

        statuses = {binding.binding_public_id: status for binding, status in state.list_bindings()}
        assert statuses == {BINDING_A: "revoked", BINDING_B: "active"}
        assert credentials.deletes == [BINDING_A]
        assert credentials.get(BINDING_A) is None
        assert credentials.get(BINDING_B) == CREDENTIAL_B
        assert client_b.is_running
        assert any(
            connection.binding_id == BINDING_B and not connection.closed.is_set()
            for connection in gateway.connections
        )
        await client_b.stop()
        await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=5.0)
