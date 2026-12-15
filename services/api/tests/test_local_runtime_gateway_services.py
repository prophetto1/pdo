from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import grpc
import pytest

from app.local_runtime_bindings import (
    AuthenticatedBinding,
    BindingView,
    ClientFrameAcceptance,
    ServerOutboxFrame,
    OutOfOrderClientFrameError,
    RedeemedBinding,
    ServerCursorError,
)
from app.local_runtime_gateway.auth import BindingAuthInterceptor
from app.local_runtime_gateway.frames import (
    MAX_CONTROL_FRAME_BYTES,
    FrameValidationError,
    utc_timestamp,
    validate_client_frame,
    validate_client_hello,
)
from app.local_runtime_gateway.observability import LocalRuntimeGatewayMetrics
from app.local_runtime_gateway.registry import GatewaySessionRegistry
from app.local_runtime_gateway.services import (
    LocalRuntimeControlService,
    LocalRuntimeEnrollmentService,
)
from pdo.local_runtime.v1 import (
    common_pb2,
    control_pb2,
    control_pb2_grpc,
    enrollment_pb2,
    enrollment_pb2_grpc,
)


CREDENTIAL = "D" * 40
BINDING_ID = "lrb_service_test"
INSTALLATION_ID = "11111111-1111-4111-8111-111111111111"
ORGANIZATION_ID = "22222222-2222-4222-8222-222222222222"
PROJECT_ID = "33333333-3333-4333-8333-333333333333"
CAPABILITIES = (
    "runtime.capabilities.read",
    "runtime.diagnostics.echo",
    "runtime.events.write",
    "runtime.health.read",
)


def _binding_view() -> BindingView:
    now = datetime(2026, 8, 24, 20, 0, tzinfo=UTC)
    return BindingView(
        binding_public_id=BINDING_ID,
        organization_id=ORGANIZATION_ID,
        project_id=PROJECT_ID,
        organization_public_id="org_service_test",
        project_public_id="project_service_test",
        created_by_user_id="44444444-4444-4444-8444-444444444444",
        installation_id=INSTALLATION_ID,
        machine_label="Gateway service test",
        runtime_platform="windows",
        runtime_version="0.1.0",
        protocol_version=1,
        capabilities=CAPABILITIES,
        status="active",
        last_accepted_client_sequence=0,
        next_server_sequence=1,
        last_acknowledged_server_sequence=0,
        last_connected_at=None,
        last_seen_at=None,
        last_disconnected_at=None,
        revoked_at=None,
        created_at=now,
        updated_at=now,
    )


class _BindingService:
    def __init__(self) -> None:
        self.client_cursor = 0
        self.last_message_id: str | None = None
        self.effect_count = 0
        self.timeline: list[str] = []
        self.server_ack = 0
        self.server_ack_message_id: str | None = None
        self.next_server_sequence = 1
        self.pending = ()
        self.replay_after_sequences: list[int] = []

    def _authenticated(self) -> AuthenticatedBinding:
        view = _binding_view()
        return AuthenticatedBinding(
            binding_public_id=view.binding_public_id,
            organization_id=view.organization_id,
            project_id=view.project_id,
            organization_public_id=view.organization_public_id,
            project_public_id=view.project_public_id,
            created_by_user_id=view.created_by_user_id,
            installation_id=view.installation_id,
            machine_label=view.machine_label,
            runtime_platform=view.runtime_platform,
            runtime_version=view.runtime_version,
            protocol_version=view.protocol_version,
            capabilities=view.capabilities,
            last_accepted_client_sequence=self.client_cursor,
            last_acknowledged_server_sequence=self.server_ack,
            next_server_sequence=self.next_server_sequence,
        )

    def authenticate_binding(self, *, credential: str) -> AuthenticatedBinding:
        if credential != CREDENTIAL:
            raise ValueError("authentication failed")
        return self._authenticated()

    def redeem_enrollment(self, **kwargs) -> RedeemedBinding:
        self.timeline.append(f"redeemed:{kwargs['enrollment_secret']}")
        return RedeemedBinding(
            binding=_binding_view(),
            binding_credential="E" * 40,
        )

    def accept_client_frame(self, **kwargs) -> ClientFrameAcceptance:
        sequence = kwargs["sequence"]
        message_id = kwargs["message_id"]
        if sequence <= self.client_cursor:
            if sequence == self.client_cursor and message_id != self.last_message_id:
                raise OutOfOrderClientFrameError("identity changed")
            self.timeline.append(f"replayed:{sequence}")
            return ClientFrameAcceptance(self.client_cursor, False)
        if sequence != self.client_cursor + 1:
            raise OutOfOrderClientFrameError("gap")
        acknowledged_sequence = kwargs.get("acknowledged_server_sequence")
        if acknowledged_sequence is not None:
            if acknowledged_sequence <= self.server_ack:
                raise ServerCursorError("server acknowledgement is stale")
            self.server_ack = acknowledged_sequence
            self.server_ack_message_id = kwargs["acknowledged_server_message_id"]
            self.timeline.append(f"server-ack:{self.server_ack}")
        self.client_cursor = sequence
        self.last_message_id = message_id
        self.effect_count += 1
        self.timeline.append(f"accepted:{sequence}")
        return ClientFrameAcceptance(sequence, True)

    def list_unacknowledged_server_frames(self, **kwargs):
        self.replay_after_sequences.append(kwargs["after_sequence"])
        return self.pending

    def mark_connected(self, **kwargs) -> None:
        self.timeline.append(f"connected:{kwargs['binding_public_id']}")

    def mark_disconnected(self, **kwargs) -> None:
        self.timeline.append(f"disconnected:{kwargs['binding_public_id']}")


class _RecordingRegistry(GatewaySessionRegistry):
    def __init__(self, service: _BindingService) -> None:
        super().__init__(service)
        self.server_ack_updates: list[tuple[str, int]] = []

    async def record_server_ack(self, binding_public_id: str, sequence: int) -> None:
        self.server_ack_updates.append((binding_public_id, sequence))
        await super().record_server_ack(binding_public_id, sequence)


@asynccontextmanager
async def _gateway(
    service: _BindingService,
    *,
    registry: GatewaySessionRegistry | None = None,
):
    registry = registry or GatewaySessionRegistry(service)
    server = grpc.aio.server(interceptors=[BindingAuthInterceptor(service)])
    enrollment_pb2_grpc.add_LocalRuntimeEnrollmentServiceServicer_to_server(
        LocalRuntimeEnrollmentService(service),
        server,
    )
    control_pb2_grpc.add_LocalRuntimeControlServiceServicer_to_server(
        LocalRuntimeControlService(service, registry),
        server,
    )
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    channel = grpc.aio.insecure_channel(f"127.0.0.1:{port}")
    try:
        yield (
            enrollment_pb2_grpc.LocalRuntimeEnrollmentServiceStub(channel),
            control_pb2_grpc.LocalRuntimeControlServiceStub(channel),
        )
    finally:
        await channel.close()
        await server.stop(0)


def _hello(
    *,
    binding_id: str = BINDING_ID,
    installation_id: str = INSTALLATION_ID,
    protocol_version: int = 1,
    last_acked_server_sequence: int = 0,
    next_client_sequence: int = 1,
) -> control_pb2.ClientFrame:
    return control_pb2.ClientFrame(
        hello=control_pb2.ClientHello(
            protocol_version=protocol_version,
            binding_id=binding_id,
            installation_id=installation_id,
            last_acked_server_sequence=last_acked_server_sequence,
            next_client_sequence=next_client_sequence,
            capabilities=(
                common_pb2.CAPABILITY_RUNTIME_HEALTH_READ,
                common_pb2.CAPABILITY_RUNTIME_CAPABILITIES_READ,
                common_pb2.CAPABILITY_RUNTIME_DIAGNOSTICS_ECHO,
                common_pb2.CAPABILITY_RUNTIME_EVENTS_WRITE,
            ),
        )
    )


def _heartbeat(sequence: int, message_id: str) -> control_pb2.ClientFrame:
    return control_pb2.ClientFrame(
        metadata=common_pb2.FrameMetadata(
            binding_id=BINDING_ID,
            message_id=message_id,
            sequence=sequence,
            sent_at=utc_timestamp(),
        ),
        heartbeat=control_pb2.Heartbeat(observed_at=utc_timestamp()),
    )


def _metadata(sequence: int) -> common_pb2.FrameMetadata:
    return common_pb2.FrameMetadata(
        binding_id=BINDING_ID,
        message_id=str(uuid.uuid4()),
        sequence=sequence,
        sent_at=utc_timestamp(),
    )


async def _frames(*frames):
    for frame in frames:
        yield frame


async def _responses(stub, *frames):
    call = stub.Connect(
        _frames(*frames),
        metadata=(("authorization", f"Bearer {CREDENTIAL}"),),
    )
    return [response async for response in call]


def _pending_diagnostic_frames(count: int) -> tuple[ServerOutboxFrame, ...]:
    created_at = datetime(2026, 8, 24, 20, 0, tzinfo=UTC)
    rows = []
    for sequence in range(1, count + 1):
        stored = control_pb2.ServerFrame(
            diagnostic_request=control_pb2.DiagnosticRequest(
                request_id=str(uuid.uuid4()),
                echo_payload=f"replay-{sequence}".encode(),
            )
        )
        rows.append(
            ServerOutboxFrame(
                binding_public_id=BINDING_ID,
                message_id=str(uuid.uuid4()),
                sequence=sequence,
                frame_kind="diagnostic_request",
                serialized_frame=stored.SerializeToString(),
                created_at=created_at,
            )
        )
    return tuple(rows)


@pytest.mark.asyncio
async def test_server_hello_precedes_durable_ack_and_duplicate_replay_is_not_reapplied() -> None:
    service = _BindingService()
    message_id = str(uuid.uuid4())
    async with _gateway(service) as (_enrollment_stub, control_stub):
        responses = await _responses(
            control_stub,
            _hello(),
            _heartbeat(1, message_id),
            _heartbeat(1, message_id),
        )

    assert [item.WhichOneof("payload") for item in responses] == [
        "hello",
        "acknowledgement",
        "acknowledgement",
    ]
    assert responses[0].hello.binding_id == BINDING_ID
    assert responses[0].hello.last_accepted_client_sequence == 0
    assert responses[1].acknowledgement.acknowledged_sequence == 1
    assert responses[2].acknowledgement.acknowledged_sequence == 1
    assert service.effect_count == 1
    assert service.timeline.index("accepted:1") < service.timeline.index(
        f"disconnected:{BINDING_ID}"
    )
    assert "replayed:1" in service.timeline


@pytest.mark.asyncio
async def test_historical_replay_acknowledges_the_replayed_identity_not_high_water() -> None:
    service = _BindingService()
    first_message_id = str(uuid.uuid4())
    second_message_id = str(uuid.uuid4())
    async with _gateway(service) as (_enrollment_stub, control_stub):
        responses = await _responses(
            control_stub,
            _hello(),
            _heartbeat(1, first_message_id),
            _heartbeat(2, second_message_id),
            _heartbeat(1, first_message_id),
        )

    acknowledgements = [
        response.acknowledgement
        for response in responses
        if response.WhichOneof("payload") == "acknowledgement"
    ]
    assert [item.acknowledged_sequence for item in acknowledgements] == [1, 2, 1]
    assert [item.acknowledged_message_id for item in acknowledgements] == [
        first_message_id,
        second_message_id,
        first_message_id,
    ]
    assert service.client_cursor == 2
    assert service.effect_count == 2
    assert service.timeline.count("replayed:1") == 1


def test_hello_reconciliation_accepts_possible_backlog_and_rejects_only_proven_bad_cursors() -> None:
    service = _BindingService()
    validate_client_hello(
        _hello(next_client_sequence=4),
        service._authenticated(),
    )

    service.server_ack = 1
    service.next_server_sequence = 4
    validate_client_hello(
        _hello(last_acked_server_sequence=3),
        service._authenticated(),
    )

    service.client_cursor = 2
    with pytest.raises(FrameValidationError, match="client cursor regressed"):
        validate_client_hello(
            _hello(next_client_sequence=2),
            service._authenticated(),
        )

    service.server_ack = 2
    with pytest.raises(FrameValidationError, match="server cursor regressed"):
        validate_client_hello(
            _hello(
                last_acked_server_sequence=1,
                next_client_sequence=3,
            ),
            service._authenticated(),
        )

    service.server_ack = 1
    with pytest.raises(FrameValidationError, match="ahead of allocation"):
        validate_client_hello(
            _hello(
                last_acked_server_sequence=4,
                next_client_sequence=3,
            ),
            service._authenticated(),
        )


@pytest.mark.asyncio
async def test_queued_ahead_client_hello_allows_contiguous_replay() -> None:
    service = _BindingService()
    message_id = str(uuid.uuid4())
    async with _gateway(service) as (_enrollment_stub, control_stub):
        responses = await _responses(
            control_stub,
            _hello(next_client_sequence=4),
            _heartbeat(1, message_id),
        )

    assert [item.WhichOneof("payload") for item in responses] == [
        "hello",
        "acknowledgement",
    ]
    assert responses[-1].acknowledgement.acknowledged_sequence == 1
    assert service.client_cursor == 1
    assert service.effect_count == 1


@pytest.mark.asyncio
async def test_queued_ahead_client_hello_does_not_exempt_first_actual_gap() -> None:
    service = _BindingService()
    async with _gateway(service) as (_enrollment_stub, control_stub):
        responses = await _responses(
            control_stub,
            _hello(next_client_sequence=4),
            _heartbeat(4, str(uuid.uuid4())),
        )

    assert [item.WhichOneof("payload") for item in responses] == [
        "hello",
        "protocol_error",
    ]
    assert responses[-1].protocol_error.code == common_pb2.ProtocolError.CODE_OUT_OF_ORDER
    assert service.client_cursor == 0
    assert service.effect_count == 0


@pytest.mark.asyncio
async def test_lost_server_ack_hello_replays_from_database_cursor_without_mutation() -> None:
    service = _BindingService()
    service.server_ack = 1
    service.next_server_sequence = 4
    pending = []
    for sequence in (2, 3):
        stored = control_pb2.ServerFrame(
            diagnostic_request=control_pb2.DiagnosticRequest(
                request_id=str(uuid.uuid4()),
                echo_payload=f"replay-{sequence}".encode(),
            )
        )
        pending.append(
            ServerOutboxFrame(
                binding_public_id=BINDING_ID,
                message_id=str(uuid.uuid4()),
                sequence=sequence,
                frame_kind="diagnostic_request",
                serialized_frame=stored.SerializeToString(),
                created_at=datetime(2026, 8, 24, 20, sequence, tzinfo=UTC),
            )
        )
    service.pending = tuple(pending)

    async with _gateway(service) as (_enrollment_stub, control_stub):
        responses = await _responses(
            control_stub,
            _hello(last_acked_server_sequence=3),
        )

    assert [item.WhichOneof("payload") for item in responses] == [
        "hello",
        "diagnostic_request",
        "diagnostic_request",
    ]
    assert [item.metadata.sequence for item in responses[1:]] == [2, 3]
    assert service.replay_after_sequences == [1]
    assert service.server_ack == 1
    assert service.pending == tuple(pending)


@pytest.mark.asyncio
async def test_reconnect_streams_more_than_the_bounded_queue_without_deadlock() -> None:
    service = _BindingService()
    service.next_server_sequence = 130
    service.pending = _pending_diagnostic_frames(129)

    async with _gateway(service) as (_enrollment_stub, control_stub):
        responses = await asyncio.wait_for(
            _responses(control_stub, _hello()),
            timeout=5,
        )

    assert responses[0].WhichOneof("payload") == "hello"
    assert [response.metadata.sequence for response in responses[1:]] == list(
        range(1, 130)
    )
    assert service.replay_after_sequences == [0]


@pytest.mark.asyncio
@pytest.mark.parametrize("use_correct_server_message_id", (False, True))
async def test_new_client_frame_with_stale_server_ack_leaves_registry_unchanged(
    use_correct_server_message_id: bool,
) -> None:
    service = _BindingService()
    service.client_cursor = 1
    service.last_message_id = str(uuid.uuid4())
    service.server_ack = 1
    service.next_server_sequence = 2
    registry = _RecordingRegistry(service)
    durable_server_message_id = str(uuid.uuid4())
    acknowledged_message_id = (
        durable_server_message_id
        if use_correct_server_message_id
        else str(uuid.uuid4())
    )
    stale_ack = control_pb2.ClientFrame(
        metadata=_metadata(2),
        acknowledgement=common_pb2.Acknowledgement(
            acknowledged_message_id=acknowledged_message_id,
            acknowledged_sequence=1,
            accepted_at=utc_timestamp(),
        ),
    )

    async with _gateway(service, registry=registry) as (_enrollment_stub, control_stub):
        responses = await _responses(
            control_stub,
            _hello(
                last_acked_server_sequence=1,
                next_client_sequence=2,
            ),
            stale_ack,
        )

    assert [item.WhichOneof("payload") for item in responses] == [
        "hello",
        "protocol_error",
    ]
    assert responses[-1].protocol_error.code == common_pb2.ProtocolError.CODE_OUT_OF_ORDER
    assert service.client_cursor == 1
    assert service.server_ack == 1
    assert service.effect_count == 0
    assert service.pending == ()
    assert registry.server_ack_updates == []


@pytest.mark.asyncio
async def test_sequence_gap_yields_typed_out_of_order_and_closes() -> None:
    service = _BindingService()
    async with _gateway(service) as (_enrollment_stub, control_stub):
        responses = await _responses(
            control_stub,
            _hello(),
            _heartbeat(2, str(uuid.uuid4())),
        )
    assert [item.WhichOneof("payload") for item in responses] == [
        "hello",
        "protocol_error",
    ]
    assert responses[-1].protocol_error.code == common_pb2.ProtocolError.CODE_OUT_OF_ORDER
    assert service.effect_count == 0


@pytest.mark.asyncio
async def test_claimed_binding_mismatch_is_permission_denied_before_registration() -> None:
    service = _BindingService()
    async with _gateway(service) as (_enrollment_stub, control_stub):
        call = control_stub.Connect(
            _frames(_hello(binding_id="lrb_forged")),
            metadata=(("authorization", f"Bearer {CREDENTIAL}"),),
        )
        with pytest.raises(grpc.aio.AioRpcError) as error:
            await call.read()
    assert error.value.code() is grpc.StatusCode.PERMISSION_DENIED
    assert not any(entry.startswith("connected:") for entry in service.timeline)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_frame", "expected_code"),
    (
        (
            _heartbeat(1, str(uuid.uuid4())),
            common_pb2.ProtocolError.CODE_EXPECTED_HELLO,
        ),
        (
            _hello(protocol_version=2),
            common_pb2.ProtocolError.CODE_UNSUPPORTED_VERSION,
        ),
        (
            _hello(installation_id="55555555-5555-4555-8555-555555555555"),
            common_pb2.ProtocolError.CODE_SCOPE_MISMATCH,
        ),
    ),
)
async def test_first_frame_and_hello_contract_fail_closed(first_frame, expected_code) -> None:
    service = _BindingService()
    async with _gateway(service) as (_enrollment_stub, control_stub):
        responses = await _responses(control_stub, first_frame)
    assert len(responses) == 1
    assert responses[0].protocol_error.code == expected_code
    assert service.effect_count == 0


@pytest.mark.asyncio
async def test_enrollment_validates_then_returns_raw_binding_credential_once() -> None:
    service = _BindingService()
    request = enrollment_pb2.EnrollRequest(
        enrollment_secret="F" * 40,
        protocol_version=1,
        runtime=common_pb2.RuntimeDescriptor(
            installation_id=INSTALLATION_ID,
            machine_label="Gateway test workstation",
            platform=common_pb2.RUNTIME_PLATFORM_WINDOWS,
            runtime_version="0.1.0",
            capabilities=(common_pb2.CAPABILITY_RUNTIME_HEALTH_READ,),
        ),
    )
    async with _gateway(service) as (enrollment_stub, _control_stub):
        response = await enrollment_stub.Enroll(request)
        with pytest.raises(grpc.aio.AioRpcError) as error:
            await enrollment_stub.Enroll(
                enrollment_pb2.EnrollRequest(
                    enrollment_secret="F" * 40,
                    protocol_version=2,
                    runtime=request.runtime,
                )
            )
    assert response.binding_id == BINDING_ID
    assert response.binding_credential == "E" * 40
    assert response.organization_public_id == "org_service_test"
    assert error.value.code() is grpc.StatusCode.FAILED_PRECONDITION
    assert service.timeline.count("redeemed:" + "F" * 40) == 1


@pytest.mark.asyncio
async def test_all_bounded_client_frame_kinds_commit_before_acknowledgement() -> None:
    service = _BindingService()
    request_id = str(uuid.uuid4())
    server_message_id = str(uuid.uuid4())
    echo_payload = b"bounded-diagnostic-echo"
    stored = control_pb2.ServerFrame(
        diagnostic_request=control_pb2.DiagnosticRequest(
            request_id=request_id,
            echo_payload=echo_payload,
        )
    )
    service.pending = (
        ServerOutboxFrame(
            binding_public_id=BINDING_ID,
            message_id=server_message_id,
            sequence=1,
            frame_kind="diagnostic_request",
            serialized_frame=stored.SerializeToString(),
            created_at=datetime(2026, 8, 24, 20, 0, tzinfo=UTC),
        ),
    )
    frames = (
        _heartbeat(1, str(uuid.uuid4())),
        control_pb2.ClientFrame(
            metadata=_metadata(2),
            capability_snapshot=control_pb2.CapabilitySnapshot(
                capabilities=(common_pb2.CAPABILITY_RUNTIME_HEALTH_READ,)
            ),
        ),
        control_pb2.ClientFrame(
            metadata=_metadata(3),
            runtime_event=control_pb2.RuntimeEvent(
                kind=control_pb2.RUNTIME_EVENT_KIND_STARTED,
                safe_detail="runtime started",
            ),
        ),
        control_pb2.ClientFrame(
            metadata=_metadata(4),
            acknowledgement=common_pb2.Acknowledgement(
                acknowledged_message_id=server_message_id,
                acknowledged_sequence=1,
                accepted_at=utc_timestamp(),
            ),
        ),
        control_pb2.ClientFrame(
            metadata=_metadata(5),
            diagnostic_result=control_pb2.DiagnosticResult(
                request_id=request_id,
                echo_payload=echo_payload,
                runtime_version="0.1.0",
            ),
        ),
    )

    async with _gateway(service) as (_enrollment_stub, control_stub):
        responses = await _responses(control_stub, _hello(), *frames)

    assert [item.WhichOneof("payload") for item in responses] == [
        "hello",
        "diagnostic_request",
        "acknowledgement",
        "acknowledgement",
        "acknowledgement",
        "acknowledgement",
        "acknowledgement",
    ]
    assert service.effect_count == 5
    assert service.server_ack == 1
    assert service.server_ack_message_id == server_message_id
    assert service.timeline.index("accepted:5") < service.timeline.index(
        f"disconnected:{BINDING_ID}"
    )


def test_frame_validation_fails_closed_for_locked_bounds_and_unknown_values() -> None:
    binding = _BindingService()._authenticated()

    hello_with_metadata = _hello()
    hello_with_metadata.metadata.CopyFrom(common_pb2.FrameMetadata())
    with pytest.raises(FrameValidationError):
        validate_client_hello(hello_with_metadata, binding)

    hello_without_capabilities = _hello()
    del hello_without_capabilities.hello.capabilities[:]
    with pytest.raises(FrameValidationError):
        validate_client_hello(hello_without_capabilities, binding)

    invalid_uuid = _heartbeat(1, "not-a-uuid")
    with pytest.raises(FrameValidationError):
        validate_client_frame(
            invalid_uuid,
            binding,
            outstanding_diagnostics={},
        )

    unspecified_event = control_pb2.ClientFrame(
        metadata=_metadata(1),
        runtime_event=control_pb2.RuntimeEvent(
            kind=control_pb2.RUNTIME_EVENT_KIND_UNSPECIFIED,
        ),
    )
    with pytest.raises(FrameValidationError):
        validate_client_frame(
            unspecified_event,
            binding,
            outstanding_diagnostics={},
        )

    oversized = control_pb2.ClientFrame(
        metadata=_metadata(1),
        diagnostic_result=control_pb2.DiagnosticResult(
            request_id=str(uuid.uuid4()),
            echo_payload=b"x" * MAX_CONTROL_FRAME_BYTES,
            runtime_version="0.1.0",
        ),
    )
    with pytest.raises(FrameValidationError):
        validate_client_frame(
            oversized,
            binding,
            outstanding_diagnostics={},
        )

    unmatched_diagnostic = control_pb2.ClientFrame(
        metadata=_metadata(1),
        diagnostic_result=control_pb2.DiagnosticResult(
            request_id=str(uuid.uuid4()),
            echo_payload=b"forged",
            runtime_version="0.1.0",
        ),
    )
    with pytest.raises(FrameValidationError):
        validate_client_frame(
            unmatched_diagnostic,
            binding,
            outstanding_diagnostics={},
        )


def test_metric_attributes_reject_every_key_outside_the_safe_allow_list() -> None:
    with pytest.raises(ValueError, match="outside the allow-list"):
        LocalRuntimeGatewayMetrics.attributes(credential="forbidden")
