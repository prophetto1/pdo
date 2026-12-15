"""Typed frame construction and durable server-frame application."""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from google.protobuf.message import DecodeError
from google.protobuf.timestamp_pb2 import Timestamp

from pdo.local_runtime.v1 import common_pb2, control_pb2
from pdo_local_runtime.config import BindingConfig
from pdo_local_runtime.state import OutboxFrame, RuntimeState, StateError

PROTOCOL_VERSION = 1
MAXIMUM_FRAME_BYTES = 1_048_576
MAX_DIAGNOSTIC_BYTES = 4_096
MAX_SAFE_DETAIL_CHARS = 400
MAX_RUNTIME_VERSION_CHARS = 64
HEARTBEAT_INTERVAL_SECONDS = 20
STALE_AFTER_SECONDS = 60
FOUNDATION_CAPABILITIES = (
    common_pb2.CAPABILITY_RUNTIME_HEALTH_READ,
    common_pb2.CAPABILITY_RUNTIME_CAPABILITIES_READ,
    common_pb2.CAPABILITY_RUNTIME_DIAGNOSTICS_ECHO,
    common_pb2.CAPABILITY_RUNTIME_EVENTS_WRITE,
)

_FOUNDATION_CAPABILITY_SET = frozenset(FOUNDATION_CAPABILITIES)
_RUNTIME_EVENT_KINDS = frozenset(
    {
        control_pb2.RUNTIME_EVENT_KIND_STARTED,
        control_pb2.RUNTIME_EVENT_KIND_STOPPING,
        control_pb2.RUNTIME_EVENT_KIND_STATE_RECOVERED,
    }
)


class FrameError(ValueError):
    """A protocol failure whose message contains no frame payload data."""

    def __init__(self, code: str, safe_message: str) -> None:
        self.code = code
        super().__init__(safe_message)


@dataclass(frozen=True, slots=True)
class ValidatedServerHello:
    connection_id: str
    last_accepted_client_sequence: int
    heartbeat_interval_seconds: int
    stale_after_seconds: int
    maximum_frame_bytes: int


def utc_timestamp(value: datetime | None = None) -> Timestamp:
    timestamp = Timestamp()
    timestamp.FromDatetime((value or datetime.now(UTC)).astimezone(UTC))
    return timestamp


def _uuid(value: str, field: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise FrameError("invalid_frame", f"{field} is invalid") from None


def _timestamp(value: Timestamp, field: str) -> datetime:
    try:
        if value.seconds <= 0 or not 0 <= value.nanos <= 999_999_999:
            raise ValueError
        return value.ToDatetime(tzinfo=UTC)
    except (OverflowError, ValueError):
        raise FrameError("invalid_frame", f"{field} is invalid") from None


def _safe_text(value: str, field: str, maximum: int, *, allow_empty: bool = False) -> str:
    normalized = str(value or "")
    if (not normalized and not allow_empty) or len(normalized) > maximum:
        raise FrameError("invalid_frame", f"{field} is invalid")
    if any(unicodedata.category(character).startswith("C") for character in normalized):
        raise FrameError("invalid_frame", f"{field} is invalid")
    return normalized


def _capabilities(values: Iterable[int]) -> tuple[int, ...]:
    normalized = tuple(int(value) for value in values)
    if (
        not normalized
        or len(normalized) != len(set(normalized))
        or not set(normalized).issubset(_FOUNDATION_CAPABILITY_SET)
    ):
        raise FrameError("invalid_frame", "capabilities are invalid")
    return normalized


def _metadata(binding: BindingConfig, *, observed_at: datetime | None = None) -> common_pb2.FrameMetadata:
    return common_pb2.FrameMetadata(
        binding_id=binding.binding_public_id,
        message_id=str(uuid.uuid4()),
        sequence=0,
        sent_at=utc_timestamp(observed_at),
    )


def _enqueue(
    *,
    state: RuntimeState,
    binding: BindingConfig,
    frame_kind: str,
    frame: control_pb2.ClientFrame,
) -> OutboxFrame:
    payload = frame.SerializeToString(deterministic=True)
    if not payload or len(payload) > MAXIMUM_FRAME_BYTES:
        raise FrameError("frame_size", "client frame size is invalid")
    return state.enqueue_client_frame(binding.binding_public_id, frame_kind, payload)


def enqueue_heartbeat(
    *,
    state: RuntimeState,
    binding: BindingConfig,
    observed_at: datetime | None = None,
) -> OutboxFrame:
    now = observed_at or datetime.now(UTC)
    frame = control_pb2.ClientFrame(
        metadata=_metadata(binding, observed_at=now),
        heartbeat=control_pb2.Heartbeat(observed_at=utc_timestamp(now)),
    )
    return _enqueue(state=state, binding=binding, frame_kind="heartbeat", frame=frame)


def enqueue_capability_snapshot(
    *,
    state: RuntimeState,
    binding: BindingConfig,
    capabilities: Iterable[int] = FOUNDATION_CAPABILITIES,
) -> OutboxFrame:
    frame = control_pb2.ClientFrame(
        metadata=_metadata(binding),
        capability_snapshot=control_pb2.CapabilitySnapshot(
            capabilities=_capabilities(capabilities)
        ),
    )
    return _enqueue(
        state=state,
        binding=binding,
        frame_kind="capability_snapshot",
        frame=frame,
    )


def enqueue_runtime_event(
    *,
    state: RuntimeState,
    binding: BindingConfig,
    kind: int,
    safe_detail: str,
) -> OutboxFrame:
    if int(kind) not in _RUNTIME_EVENT_KINDS:
        raise FrameError("invalid_frame", "runtime event kind is invalid")
    detail = _safe_text(
        safe_detail,
        "runtime event detail",
        MAX_SAFE_DETAIL_CHARS,
        allow_empty=True,
    )
    frame = control_pb2.ClientFrame(
        metadata=_metadata(binding),
        runtime_event=control_pb2.RuntimeEvent(kind=int(kind), safe_detail=detail),
    )
    return _enqueue(state=state, binding=binding, frame_kind="runtime_event", frame=frame)


def _acknowledgement_candidate(
    *,
    binding: BindingConfig,
    acknowledged_message_id: str,
    acknowledged_sequence: int,
) -> tuple[str, bytes]:
    if acknowledged_sequence <= 0:
        raise FrameError("invalid_cursor", "server acknowledgement cursor is invalid")
    acknowledged_id = _uuid(acknowledged_message_id, "acknowledged_message_id")
    now = datetime.now(UTC)
    frame = control_pb2.ClientFrame(
        metadata=_metadata(binding, observed_at=now),
        acknowledgement=common_pb2.Acknowledgement(
            acknowledged_message_id=acknowledged_id,
            acknowledged_sequence=acknowledged_sequence,
            accepted_at=utc_timestamp(now),
        ),
    )
    return "acknowledgement", frame.SerializeToString(deterministic=True)


def enqueue_acknowledgement(
    *,
    state: RuntimeState,
    binding: BindingConfig,
    acknowledged_message_id: str,
    acknowledged_sequence: int,
) -> OutboxFrame:
    frame_kind, payload = _acknowledgement_candidate(
        binding=binding,
        acknowledged_message_id=acknowledged_message_id,
        acknowledged_sequence=acknowledged_sequence,
    )
    return state.enqueue_client_frame(binding.binding_public_id, frame_kind, payload)


def _diagnostic_result_candidate(
    *,
    binding: BindingConfig,
    request_id: str,
    echo_payload: bytes,
    runtime_version: str,
) -> tuple[str, bytes]:
    normalized_request_id = _uuid(request_id, "request_id")
    echo = bytes(echo_payload)
    if len(echo) > MAX_DIAGNOSTIC_BYTES:
        raise FrameError("invalid_frame", "diagnostic payload is invalid")
    version = _safe_text(runtime_version, "runtime_version", MAX_RUNTIME_VERSION_CHARS)
    frame = control_pb2.ClientFrame(
        metadata=_metadata(binding),
        diagnostic_result=control_pb2.DiagnosticResult(
            request_id=normalized_request_id,
            echo_payload=echo,
            runtime_version=version,
        ),
    )
    return "diagnostic_result", frame.SerializeToString(deterministic=True)


def enqueue_diagnostic_result(
    *,
    state: RuntimeState,
    binding: BindingConfig,
    request_id: str,
    echo_payload: bytes,
    runtime_version: str,
) -> OutboxFrame:
    frame_kind, payload = _diagnostic_result_candidate(
        binding=binding,
        request_id=request_id,
        echo_payload=echo_payload,
        runtime_version=runtime_version,
    )
    return state.enqueue_client_frame(binding.binding_public_id, frame_kind, payload)


def client_hello_frame(
    *,
    binding: BindingConfig,
    last_acked_server_sequence: int,
    next_client_sequence: int,
    capabilities: Iterable[int] = FOUNDATION_CAPABILITIES,
) -> control_pb2.ClientFrame:
    if last_acked_server_sequence < 0 or next_client_sequence <= 0:
        raise FrameError("invalid_cursor", "client hello cursor is invalid")
    return control_pb2.ClientFrame(
        hello=control_pb2.ClientHello(
            protocol_version=PROTOCOL_VERSION,
            binding_id=binding.binding_public_id,
            installation_id=str(binding.installation_id),
            last_acked_server_sequence=last_acked_server_sequence,
            next_client_sequence=next_client_sequence,
            capabilities=_capabilities(capabilities),
        )
    )


def client_frame_from_outbox(
    frame: OutboxFrame,
    *,
    binding: BindingConfig,
) -> control_pb2.ClientFrame:
    if frame.binding_public_id != binding.binding_public_id:
        raise FrameError("scope_mismatch", "client outbox binding scope does not match")
    if not frame.serialized_frame or len(frame.serialized_frame) > MAXIMUM_FRAME_BYTES:
        raise FrameError("frame_size", "client outbox frame size is invalid")
    parsed = control_pb2.ClientFrame()
    try:
        parsed.ParseFromString(frame.serialized_frame)
    except DecodeError:
        raise FrameError("invalid_frame", "client outbox frame is invalid") from None
    if (
        parsed.WhichOneof("payload") != frame.frame_kind
        or not parsed.HasField("metadata")
        or parsed.metadata.binding_id != binding.binding_public_id
        or parsed.metadata.message_id != frame.message_id
        or parsed.metadata.sequence != frame.sequence
    ):
        raise FrameError("invalid_frame", "client outbox frame identity is invalid")
    _uuid(parsed.metadata.message_id, "message_id")
    _timestamp(parsed.metadata.sent_at, "sent_at")
    return parsed


def validate_server_hello(
    frame: control_pb2.ServerFrame,
    *,
    binding: BindingConfig,
) -> ValidatedServerHello:
    if frame.ByteSize() > MAXIMUM_FRAME_BYTES or frame.WhichOneof("payload") != "hello":
        raise FrameError("expected_hello", "the first server frame must be a hello")
    if frame.HasField("metadata"):
        raise FrameError("invalid_frame", "server hello metadata is invalid")
    hello = frame.hello
    if hello.protocol_version != PROTOCOL_VERSION:
        raise FrameError("unsupported_protocol", "server protocol is unsupported")
    if hello.binding_id != binding.binding_public_id:
        raise FrameError("scope_mismatch", "server hello binding scope does not match")
    connection_id = _uuid(hello.connection_id, "connection_id")
    if (
        hello.heartbeat_interval_seconds != HEARTBEAT_INTERVAL_SECONDS
        or hello.stale_after_seconds != STALE_AFTER_SECONDS
        or hello.maximum_frame_bytes != MAXIMUM_FRAME_BYTES
    ):
        raise FrameError("limit_mismatch", "server hello limits do not match")
    _timestamp(hello.connected_at, "connected_at")
    return ValidatedServerHello(
        connection_id=connection_id,
        last_accepted_client_sequence=int(hello.last_accepted_client_sequence),
        heartbeat_interval_seconds=int(hello.heartbeat_interval_seconds),
        stale_after_seconds=int(hello.stale_after_seconds),
        maximum_frame_bytes=int(hello.maximum_frame_bytes),
    )


def _validated_server_metadata(
    frame: control_pb2.ServerFrame,
    binding: BindingConfig,
) -> tuple[str, int]:
    if not frame.HasField("metadata"):
        raise FrameError("invalid_frame", "server frame metadata is required")
    metadata = frame.metadata
    if metadata.binding_id != binding.binding_public_id:
        raise FrameError("scope_mismatch", "server frame binding scope does not match")
    message_id = _uuid(metadata.message_id, "message_id")
    if metadata.sequence <= 0:
        raise FrameError("invalid_cursor", "server frame cursor is invalid")
    _timestamp(metadata.sent_at, "sent_at")
    return message_id, int(metadata.sequence)


def _existing_acknowledgement(
    *,
    state: RuntimeState,
    binding: BindingConfig,
    acknowledged_message_id: str,
    acknowledged_sequence: int,
) -> tuple[str, bytes] | None:
    for row in state.list_client_outbox(binding.binding_public_id, after_sequence=0):
        if row.frame_kind != "acknowledgement":
            continue
        parsed = client_frame_from_outbox(row, binding=binding)
        acknowledgement = parsed.acknowledgement
        if (
            acknowledgement.acknowledged_message_id == acknowledged_message_id
            and acknowledgement.acknowledged_sequence == acknowledged_sequence
        ):
            return row.frame_kind, row.serialized_frame
    return None


def _process_server_acknowledgement(
    *,
    state: RuntimeState,
    binding: BindingConfig,
    frame: control_pb2.ServerFrame,
) -> tuple[OutboxFrame, ...]:
    if frame.HasField("metadata"):
        raise FrameError("invalid_frame", "server acknowledgement metadata is invalid")
    acknowledgement = frame.acknowledgement
    message_id = _uuid(acknowledgement.acknowledged_message_id, "acknowledged_message_id")
    sequence = int(acknowledgement.acknowledged_sequence)
    if sequence <= 0 or not acknowledgement.HasField("accepted_at"):
        raise FrameError("invalid_cursor", "server acknowledgement is invalid")
    _timestamp(acknowledgement.accepted_at, "accepted_at")
    _, current, _ = state.binding_cursors(binding.binding_public_id)
    if sequence <= current:
        return ()
    rows = state.list_client_outbox(binding.binding_public_id, after_sequence=sequence - 1)
    if not rows or rows[0].sequence != sequence or rows[0].message_id != message_id:
        raise FrameError("cursor_mismatch", "server acknowledgement identity is invalid")
    try:
        state.acknowledge_client_sequence(binding.binding_public_id, sequence)
    except StateError as error:
        raise FrameError("cursor_mismatch", "server acknowledgement cursor is invalid") from error
    return ()


def process_server_frame(
    *,
    state: RuntimeState,
    binding: BindingConfig,
    frame: control_pb2.ServerFrame,
    runtime_version: str,
) -> tuple[OutboxFrame, ...]:
    """Durably apply one post-hello server frame and return committed replies."""

    if frame.ByteSize() > MAXIMUM_FRAME_BYTES:
        raise FrameError("frame_size", "server frame exceeds the maximum size")
    payload = frame.WhichOneof("payload")
    if payload == "acknowledgement":
        return _process_server_acknowledgement(state=state, binding=binding, frame=frame)
    if payload == "protocol_error":
        _safe_text(frame.protocol_error.safe_message, "protocol error", MAX_SAFE_DETAIL_CHARS)
        raise FrameError("remote_protocol_error", "server reported a protocol error")
    if payload not in {"diagnostic_request", "revoke_notice"}:
        raise FrameError("invalid_frame", "server frame payload is invalid")

    message_id, sequence = _validated_server_metadata(frame, binding)
    already_processed = state.server_frame_processed(
        binding.binding_public_id,
        sequence,
        message_id,
    )
    acknowledgement = _existing_acknowledgement(
        state=state,
        binding=binding,
        acknowledged_message_id=message_id,
        acknowledged_sequence=sequence,
    )
    if acknowledgement is None:
        acknowledgement = _acknowledgement_candidate(
            binding=binding,
            acknowledged_message_id=message_id,
            acknowledged_sequence=sequence,
        )

    resulting_frames: tuple[tuple[str, bytes], ...]
    mark_revoked = False
    if payload == "diagnostic_request":
        request = frame.diagnostic_request
        request_id = _uuid(request.request_id, "request_id")
        echo = bytes(request.echo_payload)
        if len(echo) > MAX_DIAGNOSTIC_BYTES:
            raise FrameError("invalid_frame", "diagnostic request is invalid")
        if already_processed:
            resulting_frames = (acknowledgement,)
        else:
            diagnostic_result = _diagnostic_result_candidate(
                binding=binding,
                request_id=request_id,
                echo_payload=echo,
                runtime_version=runtime_version,
            )
            resulting_frames = (acknowledgement, diagnostic_result)
    else:
        _safe_text(
            frame.revoke_notice.safe_reason,
            "revocation reason",
            MAX_SAFE_DETAIL_CHARS,
            allow_empty=True,
        )
        if not frame.revoke_notice.HasField("revoked_at"):
            raise FrameError("invalid_frame", "revocation timestamp is invalid")
        _timestamp(frame.revoke_notice.revoked_at, "revoked_at")
        resulting_frames = (acknowledgement,)
        mark_revoked = not already_processed

    try:
        return state.record_processed_server_frame(
            binding.binding_public_id,
            sequence,
            message_id,
            resulting_frames=resulting_frames,
            mark_binding_revoked=mark_revoked,
        )
    except StateError as error:
        raise FrameError("state_rejected", "server frame could not be applied") from error
