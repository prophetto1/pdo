from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

import pytest

from pdo.local_runtime.v1 import common_pb2, control_pb2
from pdo_local_runtime.config import BindingConfig
from pdo_local_runtime.state import MAX_CONTROL_FRAME_BYTES, RuntimeState, StateError


def _binding(binding_id: str, project_id: str) -> BindingConfig:
    return BindingConfig(
        binding_public_id=binding_id,
        organization_public_id="organizationstate",
        project_public_id=project_id,
        installation_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
        grpc_target="runtime.example.test:443",
        protocol_version=1,
        allow_insecure_loopback=False,
        credential_account=f"binding:{binding_id}",
    )


def _frame(
    binding_id: str,
    message_id: str | None = None,
    *,
    safe_detail: str = "started",
) -> bytes:
    return control_pb2.ClientFrame(
        metadata=common_pb2.FrameMetadata(
            binding_id=binding_id,
            message_id=message_id or str(uuid.uuid4()),
            sequence=0,
        ),
        runtime_event=control_pb2.RuntimeEvent(
            kind=control_pb2.RUNTIME_EVENT_KIND_STARTED,
            safe_detail=safe_detail,
        ),
    ).SerializeToString()


def _heartbeat_frame(binding_id: str, message_id: str) -> bytes:
    return control_pb2.ClientFrame(
        metadata=common_pb2.FrameMetadata(
            binding_id=binding_id,
            message_id=message_id,
            sequence=0,
        ),
        heartbeat=control_pb2.Heartbeat(),
    ).SerializeToString()


def _acknowledgement_frame(binding_id: str, message_id: str) -> bytes:
    return control_pb2.ClientFrame(
        metadata=common_pb2.FrameMetadata(
            binding_id=binding_id,
            message_id=message_id,
            sequence=0,
        ),
        acknowledgement=common_pb2.Acknowledgement(
            acknowledged_message_id=str(uuid.uuid4()),
            acknowledged_sequence=1,
        ),
    ).SerializeToString()


def test_schema_pragmas_installation_id_and_migration_survive_reopen(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    state = RuntimeState(path)
    installation_id = state.get_or_create_installation_id()
    state.close()

    reopened = RuntimeState(path)
    assert reopened.get_or_create_installation_id() == installation_id
    pragmas = reopened.inspect_pragmas()
    assert pragmas == {
        "journal_mode": "wal",
        "foreign_keys": 1,
        "busy_timeout": 5000,
        "synchronous": 2,
        "user_version": 1,
    }
    with sqlite3.connect(path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert {
        "runtime_metadata",
        "bindings",
        "client_outbox",
        "processed_server_frames",
    }.issubset(tables)


def test_binding_rows_are_project_isolated_and_contain_no_raw_credential(tmp_path: Path) -> None:
    state = RuntimeState(tmp_path / "state.sqlite3")
    first = _binding("lrb_state_first", "projectfirst")
    second = _binding("lrb_state_second", "projectsecond")
    state.add_binding(first)
    state.add_binding(second)

    assert state.list_active_bindings() == (first, second)
    assert first.credential_account != second.credential_account
    sentinel = b"RAW-BINDING-CREDENTIAL-SENTINEL"
    assert sentinel not in state.database_path.read_bytes()
    assert sentinel.decode() not in repr(first)


def test_outbox_allocation_serialization_and_contiguous_ack_are_atomic(tmp_path: Path) -> None:
    state = RuntimeState(tmp_path / "state.sqlite3")
    binding = _binding("lrb_state_outbox", "projectoutbox")
    state.add_binding(binding)

    first = state.enqueue_client_frame(
        binding.binding_public_id,
        "runtime_event",
        _frame(binding.binding_public_id),
    )
    second = state.enqueue_client_frame(
        binding.binding_public_id,
        "runtime_event",
        _frame(binding.binding_public_id),
    )

    assert (first.sequence, second.sequence) == (1, 2)
    assert control_pb2.ClientFrame.FromString(first.serialized_frame).metadata.sequence == 1
    assert [row.sequence for row in state.list_client_outbox(binding.binding_public_id, 0)] == [
        1,
        2,
    ]
    with pytest.raises(StateError, match="contiguous"):
        state.acknowledge_client_sequence(binding.binding_public_id, 3)
    state.acknowledge_client_sequence(binding.binding_public_id, 1)
    assert [row.sequence for row in state.list_client_outbox(binding.binding_public_id, 0)] == [2]
    state.acknowledge_client_sequence(binding.binding_public_id, 2)
    assert state.list_client_outbox(binding.binding_public_id, 0) == ()


def test_outbox_message_id_reuse_requires_the_exact_kind_and_bytes(tmp_path: Path) -> None:
    state = RuntimeState(tmp_path / "state.sqlite3")
    binding = _binding("lrb_state_identity", "projectidentity")
    state.add_binding(binding)
    message_id = str(uuid.uuid4())
    original = _frame(binding.binding_public_id, message_id)

    first = state.enqueue_client_frame(
        binding.binding_public_id,
        "runtime_event",
        original,
    )
    exact_duplicate = state.enqueue_client_frame(
        binding.binding_public_id,
        "runtime_event",
        original,
    )
    assert exact_duplicate == first

    with pytest.raises(StateError, match="identity"):
        state.enqueue_client_frame(
            binding.binding_public_id,
            "runtime_event",
            _frame(binding.binding_public_id, message_id, safe_detail="changed"),
        )
    with pytest.raises(StateError, match="identity"):
        state.enqueue_client_frame(
            binding.binding_public_id,
            "heartbeat",
            _heartbeat_frame(binding.binding_public_id, message_id),
        )

    assert state.list_client_outbox(binding.binding_public_id, 0) == (first,)
    assert state.binding_cursors(binding.binding_public_id) == (2, 0, 0)


def test_server_receipt_cursor_and_message_ids_survive_reopen(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    binding = _binding("lrb_state_server", "projectserver")
    state = RuntimeState(path)
    state.add_binding(binding)
    message_id = str(uuid.uuid4())
    state.record_processed_server_frame(binding.binding_public_id, 1, message_id)
    state.close()

    reopened = RuntimeState(path)
    assert reopened.server_frame_processed(binding.binding_public_id, 1, message_id)
    assert reopened.binding_cursors(binding.binding_public_id) == (1, 0, 1)
    with pytest.raises(StateError, match="identity"):
        reopened.record_processed_server_frame(
            binding.binding_public_id,
            1,
            str(uuid.uuid4()),
        )


def test_server_receipt_and_resulting_outbox_share_one_transaction(tmp_path: Path) -> None:
    state = RuntimeState(tmp_path / "state.sqlite3")
    binding = _binding("lrb_state_atomic", "projectatomic")
    state.add_binding(binding)
    server_message_id = str(uuid.uuid4())

    with pytest.raises(StateError, match="serialization"):
        state.record_processed_server_frame(
            binding.binding_public_id,
            1,
            server_message_id,
            resulting_frames=(("diagnostic_result", b"not-protobuf"),),
        )

    assert not state.server_frame_processed(binding.binding_public_id, 1, server_message_id)
    assert state.binding_cursors(binding.binding_public_id) == (1, 0, 0)
    result_frame = control_pb2.ClientFrame(
        metadata=common_pb2.FrameMetadata(
            binding_id=binding.binding_public_id,
            message_id=str(uuid.uuid4()),
            sequence=0,
        ),
        diagnostic_result=control_pb2.DiagnosticResult(
            request_id=str(uuid.uuid4()),
            echo_payload=b"atomic",
            runtime_version="0.1.0",
        ),
    ).SerializeToString()
    outbox = state.record_processed_server_frame(
        binding.binding_public_id,
        1,
        server_message_id,
        resulting_frames=(("diagnostic_result", result_frame),),
    )

    assert [frame.sequence for frame in outbox] == [1]
    assert state.server_frame_processed(binding.binding_public_id, 1, server_message_id)
    assert state.binding_cursors(binding.binding_public_id) == (2, 0, 1)


def test_duplicate_server_receipt_reuses_or_reenqueues_only_acknowledgement(
    tmp_path: Path,
) -> None:
    state = RuntimeState(tmp_path / "state.sqlite3")
    binding = _binding("lrb_state_duplicate_ack", "projectduplicateack")
    state.add_binding(binding)
    server_message_id = str(uuid.uuid4())
    acknowledgement = _acknowledgement_frame(
        binding.binding_public_id,
        str(uuid.uuid4()),
    )
    one_time_effect = _frame(binding.binding_public_id, str(uuid.uuid4()))

    first = state.record_processed_server_frame(
        binding.binding_public_id,
        1,
        server_message_id,
        resulting_frames=(
            ("acknowledgement", acknowledgement),
            ("runtime_event", one_time_effect),
        ),
    )
    duplicate = state.record_processed_server_frame(
        binding.binding_public_id,
        1,
        server_message_id,
        resulting_frames=(
            ("acknowledgement", acknowledgement),
            ("runtime_event", one_time_effect),
        ),
    )

    assert duplicate == (first[0],)
    assert [row.frame_kind for row in state.list_client_outbox(
        binding.binding_public_id,
        0,
    )] == ["acknowledgement", "runtime_event"]

    state.acknowledge_client_sequence(binding.binding_public_id, 2)
    reenqueued = state.record_processed_server_frame(
        binding.binding_public_id,
        1,
        server_message_id,
        resulting_frames=(
            ("acknowledgement", acknowledgement),
            ("runtime_event", one_time_effect),
        ),
    )
    assert len(reenqueued) == 1
    assert reenqueued[0].frame_kind == "acknowledgement"
    assert reenqueued[0].sequence == 3
    assert [row.frame_kind for row in state.list_client_outbox(
        binding.binding_public_id,
        0,
    )] == ["acknowledgement"]


def test_server_receipt_and_client_ack_cleanup_share_one_transaction(
    tmp_path: Path,
) -> None:
    state = RuntimeState(tmp_path / "state.sqlite3")
    binding = _binding("lrb_state_ack_atomic", "projectackatomic")
    state.add_binding(binding)
    first = state.enqueue_client_frame(
        binding.binding_public_id,
        "runtime_event",
        _frame(binding.binding_public_id),
    )
    second = state.enqueue_client_frame(
        binding.binding_public_id,
        "runtime_event",
        _frame(binding.binding_public_id),
    )
    server_message_id = str(uuid.uuid4())

    with pytest.raises(StateError, match="serialization"):
        state.record_processed_server_frame(
            binding.binding_public_id,
            1,
            server_message_id,
            acknowledged_client_sequence=1,
            resulting_frames=(("runtime_event", b"not-protobuf"),),
        )

    assert not state.server_frame_processed(binding.binding_public_id, 1, server_message_id)
    assert state.binding_cursors(binding.binding_public_id) == (3, 0, 0)
    assert state.list_client_outbox(binding.binding_public_id, 0) == (first, second)

    state.record_processed_server_frame(
        binding.binding_public_id,
        1,
        server_message_id,
        acknowledged_client_sequence=1,
    )
    assert state.server_frame_processed(binding.binding_public_id, 1, server_message_id)
    assert state.binding_cursors(binding.binding_public_id) == (3, 1, 1)
    assert state.list_client_outbox(binding.binding_public_id, 0) == (second,)


def test_server_receipt_revocation_and_ack_outbox_share_one_transaction(
    tmp_path: Path,
) -> None:
    state = RuntimeState(tmp_path / "state.sqlite3")
    binding = _binding("lrb_state_revoke_atomic", "projectrevokeatomic")
    state.add_binding(binding)
    server_message_id = str(uuid.uuid4())
    acknowledgement = _acknowledgement_frame(
        binding.binding_public_id,
        str(uuid.uuid4()),
    )

    with pytest.raises(StateError, match="serialization"):
        state.record_processed_server_frame(
            binding.binding_public_id,
            1,
            server_message_id,
            resulting_frames=(("acknowledgement", b"not-protobuf"),),
            mark_binding_revoked=True,
        )

    assert not state.server_frame_processed(binding.binding_public_id, 1, server_message_id)
    assert state.list_bindings() == ((binding, "active"),)
    assert state.list_client_outbox(binding.binding_public_id, 0) == ()

    outbox = state.record_processed_server_frame(
        binding.binding_public_id,
        1,
        server_message_id,
        resulting_frames=(("acknowledgement", acknowledgement),),
        mark_binding_revoked=True,
    )
    assert len(outbox) == 1
    assert outbox[0].frame_kind == "acknowledgement"
    assert state.server_frame_processed(binding.binding_public_id, 1, server_message_id)
    assert state.list_bindings() == ((binding, "revoked"),)
    assert state.list_active_bindings() == ()


def test_frame_size_bound_is_enforced_before_sqlite_insert(tmp_path: Path) -> None:
    state = RuntimeState(tmp_path / "state.sqlite3")
    binding = _binding("lrb_state_size", "projectsize")
    state.add_binding(binding)
    with pytest.raises(StateError, match="size"):
        state.enqueue_client_frame(
            binding.binding_public_id,
            "runtime_event",
            b"x" * (MAX_CONTROL_FRAME_BYTES + 1),
        )
    assert state.list_client_outbox(binding.binding_public_id, 0) == ()
