from __future__ import annotations

import importlib
import inspect
import uuid
from pathlib import Path

import pytest
from fake_gateway import (
    BINDING_A,
    FOUNDATION_CAPABILITIES,
    INSTALLATION_ID,
    ORGANIZATION_ID,
    PROJECT_A,
    utc_timestamp,
)

from pdo.local_runtime.v1 import common_pb2, control_pb2
from pdo_local_runtime.config import BindingConfig
from pdo_local_runtime.state import OutboxFrame, RuntimeState


def _frames_module():
    return importlib.import_module("pdo_local_runtime.frames")


def _binding(target: str = "127.0.0.1:7110") -> BindingConfig:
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


def _state(tmp_path: Path) -> RuntimeState:
    state = RuntimeState(tmp_path / "state.sqlite3")
    state.add_binding(_binding())
    return state


def _parse(row: OutboxFrame) -> control_pb2.ClientFrame:
    frame = control_pb2.ClientFrame()
    frame.ParseFromString(row.serialized_frame)
    return frame


def _diagnostic_frame(
    *,
    sequence: int = 1,
    message_id: str | None = None,
    request_id: str | None = None,
    echo_payload: bytes = b"bounded diagnostic echo",
) -> control_pb2.ServerFrame:
    return control_pb2.ServerFrame(
        metadata=common_pb2.FrameMetadata(
            binding_id=BINDING_A,
            message_id=message_id or str(uuid.uuid4()),
            sequence=sequence,
            sent_at=utc_timestamp(),
        ),
        diagnostic_request=control_pb2.DiagnosticRequest(
            request_id=request_id or str(uuid.uuid4()),
            echo_payload=echo_payload,
        ),
    )


def test_foundation_frame_capabilities_and_limits_are_exact() -> None:
    frames = _frames_module()

    assert frames.FOUNDATION_CAPABILITIES == FOUNDATION_CAPABILITIES
    assert frames.MAXIMUM_FRAME_BYTES == 1_048_576
    assert frames.HEARTBEAT_INTERVAL_SECONDS == 20
    assert frames.STALE_AFTER_SECONDS == 60


def test_local_event_is_committed_before_transport_can_observe_it(tmp_path: Path) -> None:
    frames = _frames_module()
    state = _state(tmp_path)
    observed: list[OutboxFrame] = []

    committed = frames.enqueue_runtime_event(
        state=state,
        binding=_binding(),
        kind=control_pb2.RUNTIME_EVENT_KIND_STARTED,
        safe_detail="runtime started",
    )
    observed.extend(state.list_client_outbox(BINDING_A, after_sequence=0))

    assert isinstance(committed, OutboxFrame)
    assert observed == [committed]
    parsed = _parse(committed)
    assert parsed.metadata.binding_id == BINDING_A
    assert parsed.metadata.message_id == committed.message_id
    assert parsed.metadata.sequence == committed.sequence == 1
    assert parsed.runtime_event.kind == control_pb2.RUNTIME_EVENT_KIND_STARTED
    assert parsed.runtime_event.safe_detail == "runtime started"


def test_heartbeat_is_sequenced_only_through_the_sqlite_outbox(tmp_path: Path) -> None:
    frames = _frames_module()
    state = _state(tmp_path)

    first = frames.enqueue_heartbeat(state=state, binding=_binding())
    second = frames.enqueue_heartbeat(state=state, binding=_binding())

    assert [first.sequence, second.sequence] == [1, 2]
    assert first.message_id != second.message_id
    assert tuple(state.list_client_outbox(BINDING_A, 0)) == (first, second)
    assert [_parse(row).WhichOneof("payload") for row in (first, second)] == [
        "heartbeat",
        "heartbeat",
    ]


def test_diagnostic_effect_ack_and_result_commit_atomically_and_exactly_once(
    tmp_path: Path,
) -> None:
    frames = _frames_module()
    state = _state(tmp_path)
    server_frame = _diagnostic_frame()

    first = frames.process_server_frame(
        state=state,
        binding=_binding(),
        frame=server_frame,
        runtime_version="0.1.0",
    )
    replay = frames.process_server_frame(
        state=state,
        binding=_binding(),
        frame=server_frame,
        runtime_version="0.1.0",
    )

    outbox = state.list_client_outbox(BINDING_A, after_sequence=0)
    parsed = [_parse(row) for row in outbox]
    acknowledgements = [frame for frame in parsed if frame.HasField("acknowledgement")]
    results = [frame for frame in parsed if frame.HasField("diagnostic_result")]
    assert len(outbox) == 2
    assert len(acknowledgements) == 1
    assert len(results) == 1
    assert acknowledgements[0].acknowledgement.acknowledged_message_id == (
        server_frame.metadata.message_id
    )
    assert acknowledgements[0].acknowledgement.acknowledged_sequence == 1
    assert results[0].diagnostic_result.request_id == server_frame.diagnostic_request.request_id
    assert results[0].diagnostic_result.echo_payload == server_frame.diagnostic_request.echo_payload
    assert results[0].diagnostic_result.runtime_version == "0.1.0"
    assert replay == (first[0],)
    assert state.binding_cursors(BINDING_A) == (3, 0, 1)


def test_out_of_order_diagnostic_has_no_effect_receipt_result_or_ack(
    tmp_path: Path,
) -> None:
    frames = _frames_module()
    client = importlib.import_module("pdo_local_runtime.client")
    state = _state(tmp_path)
    server_frame = _diagnostic_frame(sequence=2)
    effects: list[str] = []
    kwargs = {}
    if "diagnostic_effect" in inspect.signature(frames.process_server_frame).parameters:
        kwargs["diagnostic_effect"] = lambda request: (
            effects.append(request.request_id) or bytes(request.echo_payload)
        )

    with pytest.raises(frames.FrameError, match="could not be applied"):
        frames.process_server_frame(
            state=state,
            binding=_binding(),
            frame=server_frame,
            runtime_version="0.1.0",
            **kwargs,
        )

    assert effects == []
    assert not state.server_frame_processed(
        BINDING_A,
        server_frame.metadata.sequence,
        server_frame.metadata.message_id,
    )
    assert state.binding_cursors(BINDING_A) == (1, 0, 0)
    assert state.list_client_outbox(BINDING_A, 0) == ()
    assert "diagnostic_effect" not in inspect.signature(
        frames.process_server_frame
    ).parameters
    assert "diagnostic_effect" not in inspect.signature(
        client.BindingStreamClient
    ).parameters


def test_restart_preserves_diagnostic_receipt_cursor_ack_and_result(tmp_path: Path) -> None:
    frames = _frames_module()
    database_path = tmp_path / "state.sqlite3"
    state = RuntimeState(database_path)
    state.add_binding(_binding())
    server_frame = _diagnostic_frame()
    frames.process_server_frame(
        state=state,
        binding=_binding(),
        frame=server_frame,
        runtime_version="0.1.0",
    )
    before = state.list_client_outbox(BINDING_A, 0)
    state.close()

    restarted = RuntimeState(database_path)
    after = restarted.list_client_outbox(BINDING_A, 0)

    assert after == before
    assert restarted.server_frame_processed(
        BINDING_A,
        server_frame.metadata.sequence,
        server_frame.metadata.message_id,
    )
    assert restarted.binding_cursors(BINDING_A) == (3, 0, 1)


def test_server_acknowledgement_deletes_only_durably_acknowledged_rows(tmp_path: Path) -> None:
    frames = _frames_module()
    state = _state(tmp_path)
    first = frames.enqueue_heartbeat(state=state, binding=_binding())
    second = frames.enqueue_heartbeat(state=state, binding=_binding())
    acknowledgement = control_pb2.ServerFrame(
        acknowledgement=common_pb2.Acknowledgement(
            acknowledged_message_id=first.message_id,
            acknowledged_sequence=first.sequence,
            accepted_at=utc_timestamp(),
        )
    )

    frames.process_server_frame(
        state=state,
        binding=_binding(),
        frame=acknowledgement,
        runtime_version="0.1.0",
    )

    assert state.list_client_outbox(BINDING_A, 0) == (second,)
    assert state.binding_cursors(BINDING_A) == (3, 1, 0)
