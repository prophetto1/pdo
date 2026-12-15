"""Real in-process ``grpc.aio`` gateway used by local-runtime acceptance tests."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Self

import grpc
from google.protobuf.timestamp_pb2 import Timestamp

from pdo.local_runtime.v1 import (
    common_pb2,
    control_pb2,
    control_pb2_grpc,
    enrollment_pb2,
    enrollment_pb2_grpc,
)

BINDING_A = "lrb_client_project_a"
BINDING_B = "lrb_client_project_b"
CREDENTIAL_A = "A" * 48
CREDENTIAL_B = "B" * 48
INSTALLATION_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
ORGANIZATION_ID = "org_client_tests"
PROJECT_A = "project_client_a"
PROJECT_B = "project_client_b"
FOUNDATION_CAPABILITIES = (
    common_pb2.CAPABILITY_RUNTIME_HEALTH_READ,
    common_pb2.CAPABILITY_RUNTIME_CAPABILITIES_READ,
    common_pb2.CAPABILITY_RUNTIME_DIAGNOSTICS_ECHO,
    common_pb2.CAPABILITY_RUNTIME_EVENTS_WRITE,
)


def utc_timestamp() -> Timestamp:
    value = Timestamp()
    value.FromDatetime(datetime.now(UTC))
    return value


def clone_message(message):
    clone = type(message)()
    clone.CopyFrom(message)
    return clone


@dataclass(slots=True)
class GatewayConnection:
    binding_id: str
    authorization: str
    peer: str
    hello: control_pb2.ClientFrame
    received: list[control_pb2.ClientFrame] = field(default_factory=list)
    outgoing: asyncio.Queue[object] = field(default_factory=asyncio.Queue)
    closed: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(frozen=True, slots=True)
class _AbortStream:
    code: grpc.StatusCode
    details: str


_CLOSE_STREAM = object()


class _EnrollmentService(enrollment_pb2_grpc.LocalRuntimeEnrollmentServiceServicer):
    def __init__(self, gateway: FakeGateway) -> None:
        self._gateway = gateway

    async def Enroll(self, request, context):
        self._gateway.enrollment_requests.append(clone_message(request))
        self._gateway.enrollment_deadlines.append(context.time_remaining())
        await self._gateway._notify()
        return enrollment_pb2.EnrollResponse(
            binding_id=BINDING_A,
            binding_credential=CREDENTIAL_A,
            organization_public_id=ORGANIZATION_ID,
            project_public_id=PROJECT_A,
            protocol_version=1,
            issued_at=utc_timestamp(),
            server_last_accepted_client_sequence=0,
        )


class _ControlService(control_pb2_grpc.LocalRuntimeControlServiceServicer):
    def __init__(self, gateway: FakeGateway) -> None:
        self._gateway = gateway

    async def Connect(self, request_iterator, context):
        try:
            first = await anext(request_iterator)
        except StopAsyncIteration:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected client hello")
            return

        authorization = {
            item.key: item.value for item in context.invocation_metadata()
        }.get("authorization", "")
        binding_id = first.hello.binding_id if first.WhichOneof("payload") == "hello" else ""
        connection = GatewayConnection(
            binding_id=binding_id,
            authorization=authorization,
            peer=context.peer(),
            hello=clone_message(first),
            received=[clone_message(first)],
        )
        self._gateway.connections.append(connection)
        self._gateway.received_frames.append(clone_message(first))
        await self._gateway._notify()

        if first.WhichOneof("payload") != "hello":
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "expected client hello")
            return
        expected_credential = self._gateway.credentials.get(binding_id)
        if expected_credential is None or authorization != f"Bearer {expected_credential}":
            await context.abort(grpc.StatusCode.UNAUTHENTICATED, "binding authentication failed")
            return
        if self._gateway.abort_connect_attempts > 0:
            self._gateway.abort_connect_attempts -= 1
            await context.abort(grpc.StatusCode.UNAVAILABLE, "injected connection failure")
            return
        if self._gateway.omit_server_hello_attempts > 0:
            self._gateway.omit_server_hello_attempts -= 1
            await asyncio.Future()
            return

        hello = control_pb2.ServerFrame(
            hello=control_pb2.ServerHello(
                protocol_version=1,
                connection_id=str(uuid.uuid4()),
                binding_id=binding_id,
                last_accepted_client_sequence=self._gateway.last_client_sequence.get(
                    binding_id, 0
                ),
                heartbeat_interval_seconds=20,
                stale_after_seconds=60,
                maximum_frame_bytes=1_048_576,
                connected_at=utc_timestamp(),
            )
        )
        self._gateway.sent_frames.append(clone_message(hello))
        yield hello
        if self._gateway.abort_after_server_hello_attempts > 0:
            self._gateway.abort_after_server_hello_attempts -= 1
            await context.abort(
                grpc.StatusCode.UNAVAILABLE,
                "injected post-hello connection failure",
            )
            return

        pending = tuple(
            frame
            for _, frame in sorted(
                self._gateway.pending_server_frames.get(binding_id, {}).items()
            )
        )
        for frame in pending:
            sent = clone_message(frame)
            self._gateway.sent_frames.append(sent)
            yield sent
            if self._gateway._consume_disconnect_after_server_delivery(
                binding_id, sent.metadata.sequence
            ):
                await context.abort(
                    grpc.StatusCode.UNAVAILABLE,
                    "injected loss after server delivery",
                )
                return

        reader = asyncio.create_task(
            self._gateway._read_client_frames(connection, request_iterator)
        )
        try:
            while True:
                item = await connection.outgoing.get()
                if item is _CLOSE_STREAM:
                    return
                if isinstance(item, _AbortStream):
                    await context.abort(item.code, item.details)
                    return
                assert isinstance(item, control_pb2.ServerFrame)
                sent = clone_message(item)
                self._gateway.sent_frames.append(sent)
                yield sent
                if sent.HasField("metadata") and self._gateway._consume_disconnect_after_server_delivery(
                    binding_id, sent.metadata.sequence
                ):
                    await context.abort(
                        grpc.StatusCode.UNAVAILABLE,
                        "injected loss after server delivery",
                    )
                    return
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            connection.closed.set()
            await self._gateway._notify()


class FakeGateway:
    """Controllable real gRPC server with durable-looking replay semantics."""

    def __init__(self) -> None:
        self.server: grpc.aio.Server | None = None
        self.target = ""
        self.credentials = {BINDING_A: CREDENTIAL_A, BINDING_B: CREDENTIAL_B}
        self.enrollment_requests: list[enrollment_pb2.EnrollRequest] = []
        self.enrollment_deadlines: list[float | None] = []
        self.connections: list[GatewayConnection] = []
        self.received_frames: list[control_pb2.ClientFrame] = []
        self.sent_frames: list[control_pb2.ServerFrame] = []
        self.last_client_sequence: dict[str, int] = {}
        self.client_effect_counts: dict[tuple[str, str], int] = {}
        self.server_acknowledgements: list[tuple[str, int, str]] = []
        self.diagnostic_results: list[control_pb2.DiagnosticResult] = []
        self.pending_server_frames: dict[int | str, dict[int, control_pb2.ServerFrame]] = {}
        self.next_server_sequence: dict[str, int] = {}
        self.abort_connect_attempts = 0
        self.abort_after_server_hello_attempts = 0
        self.omit_server_hello_attempts = 0
        self._disconnect_before_client_ack: set[tuple[str, int]] = set()
        self._disconnect_after_server_delivery: set[tuple[str, int]] = set()
        self._disconnect_after_client_ack: dict[str, int] = {}
        self._condition = asyncio.Condition()

    async def __aenter__(self) -> Self:
        self.server = grpc.aio.server(
            options=(
                ("grpc.max_send_message_length", 1_048_576),
                ("grpc.max_receive_message_length", 1_048_576),
            )
        )
        enrollment_pb2_grpc.add_LocalRuntimeEnrollmentServiceServicer_to_server(
            _EnrollmentService(self), self.server
        )
        control_pb2_grpc.add_LocalRuntimeControlServiceServicer_to_server(
            _ControlService(self), self.server
        )
        port = self.server.add_insecure_port("127.0.0.1:0")
        if port <= 0:
            raise RuntimeError("fake gateway could not bind a loopback port")
        self.target = f"127.0.0.1:{port}"
        await self.server.start()
        return self

    async def __aexit__(self, *_args) -> None:
        for connection in self.connections:
            if not connection.closed.is_set():
                connection.outgoing.put_nowait(_CLOSE_STREAM)
        if self.server is not None:
            await self.server.stop(0)
            await self.server.wait_for_termination()
        self.server = None

    async def _notify(self) -> None:
        async with self._condition:
            self._condition.notify_all()

    async def wait_until(self, predicate, *, timeout: float = 5.0) -> None:
        async with self._condition:
            await asyncio.wait_for(self._condition.wait_for(predicate), timeout=timeout)

    async def wait_for_connections(self, count: int, *, timeout: float = 5.0) -> None:
        await self.wait_until(lambda: len(self.connections) >= count, timeout=timeout)

    async def wait_for_client_payload(
        self,
        payload: str,
        *,
        count: int = 1,
        binding_id: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        def matching_count() -> int:
            return sum(
                frame.WhichOneof("payload") == payload
                and (binding_id is None or frame.metadata.binding_id == binding_id)
                for frame in self.received_frames
            )

        await self.wait_until(lambda: matching_count() >= count, timeout=timeout)

    def disconnect_before_client_ack(self, binding_id: str, sequence: int) -> None:
        self._disconnect_before_client_ack.add((binding_id, sequence))

    def disconnect_after_server_delivery(self, binding_id: str, sequence: int) -> None:
        self._disconnect_after_server_delivery.add((binding_id, sequence))

    async def abort_binding(
        self,
        binding_id: str,
        code: grpc.StatusCode,
    ) -> None:
        connection = next(
            (
                item
                for item in reversed(self.connections)
                if item.binding_id == binding_id and not item.closed.is_set()
            ),
            None,
        )
        if connection is None:
            raise AssertionError("binding has no open fake-gateway connection")
        connection.outgoing.put_nowait(_AbortStream(code, "injected safe stream failure"))
        await self._notify()

    def disconnect_after_client_ack(self, payload: str, *, count: int = 1) -> None:
        self._disconnect_after_client_ack[payload] = count

    def _consume_disconnect_after_server_delivery(
        self, binding_id: str, sequence: int
    ) -> bool:
        key = (binding_id, sequence)
        if key not in self._disconnect_after_server_delivery:
            return False
        self._disconnect_after_server_delivery.remove(key)
        return True

    async def _read_client_frames(self, connection, request_iterator) -> None:
        try:
            async for frame in request_iterator:
                received = clone_message(frame)
                connection.received.append(received)
                self.received_frames.append(received)
                await self._notify()
                if received.WhichOneof("payload") == "hello":
                    connection.outgoing.put_nowait(
                        _AbortStream(grpc.StatusCode.INVALID_ARGUMENT, "duplicate hello")
                    )
                    return
                sequence = received.metadata.sequence
                message_id = received.metadata.message_id
                disconnect_key = (connection.binding_id, sequence)
                if disconnect_key in self._disconnect_before_client_ack:
                    self._disconnect_before_client_ack.remove(disconnect_key)
                    connection.outgoing.put_nowait(
                        _AbortStream(
                            grpc.StatusCode.UNAVAILABLE,
                            "injected loss before client acknowledgement",
                        )
                    )
                    return
                key = (connection.binding_id, message_id)
                self.client_effect_counts.setdefault(key, 1)
                self.last_client_sequence[connection.binding_id] = max(
                    self.last_client_sequence.get(connection.binding_id, 0), sequence
                )
                payload = received.WhichOneof("payload")
                if payload == "acknowledgement":
                    acknowledgement = received.acknowledgement
                    self.server_acknowledgements.append(
                        (
                            connection.binding_id,
                            acknowledgement.acknowledged_sequence,
                            acknowledgement.acknowledged_message_id,
                        )
                    )
                    pending = self.pending_server_frames.setdefault(connection.binding_id, {})
                    for pending_sequence in tuple(pending):
                        if pending_sequence <= acknowledgement.acknowledged_sequence:
                            pending.pop(pending_sequence)
                elif payload == "diagnostic_result":
                    self.diagnostic_results.append(clone_message(received.diagnostic_result))

                connection.outgoing.put_nowait(
                    control_pb2.ServerFrame(
                        acknowledgement=common_pb2.Acknowledgement(
                            acknowledged_message_id=message_id,
                            acknowledged_sequence=sequence,
                            accepted_at=utc_timestamp(),
                        )
                    )
                )
                remaining_disconnects = self._disconnect_after_client_ack.get(payload, 0)
                if remaining_disconnects > 0:
                    if remaining_disconnects == 1:
                        self._disconnect_after_client_ack.pop(payload, None)
                    else:
                        self._disconnect_after_client_ack[payload] = remaining_disconnects - 1
                    connection.outgoing.put_nowait(
                        _AbortStream(
                            grpc.StatusCode.UNAVAILABLE,
                            "injected loss after client acknowledgement",
                        )
                    )
        except asyncio.CancelledError:
            raise
        except grpc.RpcError:
            return
        finally:
            connection.closed.set()
            await self._notify()

    async def queue_diagnostic(
        self,
        binding_id: str,
        *,
        request_id: str | None = None,
        echo_payload: bytes = b"diagnostic-echo",
    ) -> control_pb2.ServerFrame:
        frame = self._sequenced_server_frame(
            binding_id,
            diagnostic_request=control_pb2.DiagnosticRequest(
                request_id=request_id or str(uuid.uuid4()),
                echo_payload=echo_payload,
            ),
        )
        await self._publish(binding_id, frame)
        return frame

    async def queue_revoke(
        self,
        binding_id: str,
        *,
        safe_reason: str = "revoked in PDO",
    ) -> control_pb2.ServerFrame:
        frame = self._sequenced_server_frame(
            binding_id,
            revoke_notice=control_pb2.RevokeNotice(
                safe_reason=safe_reason,
                revoked_at=utc_timestamp(),
            ),
        )
        await self._publish(binding_id, frame)
        return frame

    def _sequenced_server_frame(self, binding_id: str, **payload) -> control_pb2.ServerFrame:
        sequence = self.next_server_sequence.get(binding_id, 1)
        self.next_server_sequence[binding_id] = sequence + 1
        frame = control_pb2.ServerFrame(
            metadata=common_pb2.FrameMetadata(
                binding_id=binding_id,
                message_id=str(uuid.uuid4()),
                sequence=sequence,
                sent_at=utc_timestamp(),
            ),
            **payload,
        )
        self.pending_server_frames.setdefault(binding_id, {})[sequence] = clone_message(frame)
        return frame

    async def _publish(self, binding_id: str, frame: control_pb2.ServerFrame) -> None:
        for connection in self.connections:
            if connection.binding_id == binding_id and not connection.closed.is_set():
                connection.outgoing.put_nowait(clone_message(frame))
        await self._notify()
