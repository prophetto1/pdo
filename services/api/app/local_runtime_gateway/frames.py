"""The sole protobuf-to-domain validation boundary for local-runtime frames."""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Mapping

from google.protobuf.message import DecodeError
from google.protobuf.timestamp_pb2 import Timestamp

from app.local_runtime_bindings import (
    AuthenticatedBinding,
    FOUNDATION_CAPABILITIES,
    ServerOutboxFrame,
)
from pdo.local_runtime.v1 import common_pb2, control_pb2


PROTOCOL_VERSION = 1
MAX_CONTROL_FRAME_BYTES = 1_048_576
HEARTBEAT_INTERVAL_SECONDS = 20
STALE_AFTER_SECONDS = 60
GRACEFUL_SHUTDOWN_SECONDS = 15
MAX_DIAGNOSTIC_BYTES = 4_096
MAX_SAFE_DETAIL_CHARS = 400

_MAX_MACHINE_LABEL_CHARS = 160
_MAX_RUNTIME_VERSION_CHARS = 64
_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")
_CAPABILITY_TO_NAME = {
    common_pb2.CAPABILITY_RUNTIME_HEALTH_READ: "runtime.health.read",
    common_pb2.CAPABILITY_RUNTIME_CAPABILITIES_READ: "runtime.capabilities.read",
    common_pb2.CAPABILITY_RUNTIME_DIAGNOSTICS_ECHO: "runtime.diagnostics.echo",
    common_pb2.CAPABILITY_RUNTIME_EVENTS_WRITE: "runtime.events.write",
}
_RUNTIME_EVENT_KINDS = {
    control_pb2.RUNTIME_EVENT_KIND_STARTED,
    control_pb2.RUNTIME_EVENT_KIND_STOPPING,
    control_pb2.RUNTIME_EVENT_KIND_STATE_RECOVERED,
}


class FrameValidationError(ValueError):
    def __init__(self, code: int, safe_message: str, *, related_message_id: str = ""):
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message
        self.related_message_id = related_message_id


@dataclass(frozen=True, slots=True)
class ValidatedClientFrame:
    frame_kind: str
    message_id: str
    sequence: int
    acknowledged_server_message_id: str | None = None
    acknowledged_server_sequence: int | None = None
    diagnostic_request_id: str | None = None
    heartbeat_observed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ValidatedRuntimeDescriptor:
    installation_id: str
    machine_label: str
    runtime_platform: str
    runtime_version: str
    capabilities: tuple[str, ...]


def utc_timestamp(value: datetime | None = None) -> Timestamp:
    timestamp = Timestamp()
    timestamp.FromDatetime((value or datetime.now(UTC)).astimezone(UTC))
    return timestamp


def _uuid(value: str, field: str, *, code: int = common_pb2.ProtocolError.CODE_INVALID_FRAME) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError) as error:
        raise FrameValidationError(code, f"{field} is invalid") from error


def _bounded_text(value: str, field: str, maximum: int) -> str:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > maximum:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            f"{field} is invalid",
        )
    if _CONTROL_CHARACTER.search(normalized) or any(
        unicodedata.category(character).startswith("C") for character in normalized
    ):
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            f"{field} is invalid",
        )
    return normalized


def _timestamp(message, field: str) -> datetime:
    if message is None:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            f"{field} is invalid",
        )
    try:
        if not (-62_135_596_800 <= message.seconds <= 253_402_300_799):
            raise ValueError("timestamp seconds are outside the protobuf range")
        if not (0 <= message.nanos <= 999_999_999):
            raise ValueError("timestamp nanos are outside the protobuf range")
        value = message.ToDatetime(tzinfo=UTC)
    except (OverflowError, ValueError) as error:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            f"{field} is invalid",
        ) from error
    if message.seconds <= 0:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            f"{field} is invalid",
        )
    return value


def capability_names(values, *, allowed: frozenset[str]) -> tuple[str, ...]:
    names: list[str] = []
    for value in values:
        name = _CAPABILITY_TO_NAME.get(int(value))
        if name is None:
            raise FrameValidationError(
                common_pb2.ProtocolError.CODE_INVALID_FRAME,
                "capabilities are invalid",
            )
        names.append(name)
    if not names or len(names) != len(set(names)) or not set(names).issubset(allowed):
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "capabilities are invalid",
        )
    return tuple(sorted(names))


def validate_runtime_descriptor(runtime) -> ValidatedRuntimeDescriptor:
    installation_id = _uuid(runtime.installation_id, "installation_id")
    if runtime.platform != common_pb2.RUNTIME_PLATFORM_WINDOWS:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "runtime platform is invalid",
        )
    return ValidatedRuntimeDescriptor(
        installation_id=installation_id,
        machine_label=_bounded_text(
            runtime.machine_label,
            "machine_label",
            _MAX_MACHINE_LABEL_CHARS,
        ),
        runtime_platform="windows",
        runtime_version=_bounded_text(
            runtime.runtime_version,
            "runtime_version",
            _MAX_RUNTIME_VERSION_CHARS,
        ),
        capabilities=capability_names(
            runtime.capabilities,
            allowed=FOUNDATION_CAPABILITIES,
        ),
    )


def validate_client_hello(
    frame: control_pb2.ClientFrame,
    binding: AuthenticatedBinding,
) -> tuple[str, ...]:
    if frame.ByteSize() > MAX_CONTROL_FRAME_BYTES:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "frame exceeds the maximum size",
        )
    if frame.WhichOneof("payload") != "hello":
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_EXPECTED_HELLO,
            "the first client frame must be a hello",
        )
    if frame.HasField("metadata"):
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "hello metadata is not allowed",
        )
    hello = frame.hello
    if hello.protocol_version != PROTOCOL_VERSION:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_UNSUPPORTED_VERSION,
            "protocol version is unsupported",
        )
    if hello.binding_id != binding.binding_public_id:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_SCOPE_MISMATCH,
            "binding scope does not match",
        )
    if _uuid(hello.installation_id, "installation_id") != binding.installation_id:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_SCOPE_MISMATCH,
            "installation scope does not match",
        )
    expected_client_sequence = binding.last_accepted_client_sequence + 1
    if hello.next_client_sequence < expected_client_sequence:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_OUT_OF_ORDER,
            "client cursor regressed",
        )
    highest_allocated_server_sequence = binding.next_server_sequence - 1
    if hello.last_acked_server_sequence < binding.last_acknowledged_server_sequence:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_OUT_OF_ORDER,
            "server cursor regressed",
        )
    if hello.last_acked_server_sequence > highest_allocated_server_sequence:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_OUT_OF_ORDER,
            "server cursor is ahead of allocation",
        )
    return capability_names(
        hello.capabilities,
        allowed=frozenset(binding.capabilities),
    )


def validate_client_frame(
    frame: control_pb2.ClientFrame,
    binding: AuthenticatedBinding,
    *,
    outstanding_diagnostics: Mapping[str, bytes],
    semantic_validation: bool = True,
) -> ValidatedClientFrame:
    if frame.ByteSize() > MAX_CONTROL_FRAME_BYTES:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "frame exceeds the maximum size",
        )
    payload = frame.WhichOneof("payload")
    if payload in {None, "hello"}:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "client frame payload is invalid",
        )
    if not frame.HasField("metadata"):
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "frame metadata is required",
        )
    metadata = frame.metadata
    message_id = _uuid(metadata.message_id, "message_id")
    if metadata.binding_id != binding.binding_public_id:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_SCOPE_MISMATCH,
            "binding scope does not match",
            related_message_id=message_id,
        )
    if metadata.sequence <= 0:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_OUT_OF_ORDER,
            "client sequence is invalid",
            related_message_id=message_id,
        )
    if not metadata.HasField("sent_at"):
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "sent_at is invalid",
            related_message_id=message_id,
        )
    _timestamp(metadata.sent_at, "sent_at")

    acknowledged_message_id: str | None = None
    acknowledged_sequence: int | None = None
    request_id: str | None = None
    heartbeat_observed_at: datetime | None = None
    if payload == "heartbeat":
        if not frame.heartbeat.HasField("observed_at"):
            raise FrameValidationError(
                common_pb2.ProtocolError.CODE_INVALID_FRAME,
                "heartbeat timestamp is invalid",
                related_message_id=message_id,
            )
        heartbeat_observed_at = _timestamp(
            frame.heartbeat.observed_at,
            "heartbeat timestamp",
        )
    elif payload == "acknowledgement":
        acknowledged_message_id = _uuid(
            frame.acknowledgement.acknowledged_message_id,
            "acknowledged_message_id",
        )
        if frame.acknowledgement.acknowledged_sequence <= 0:
            raise FrameValidationError(
                common_pb2.ProtocolError.CODE_INVALID_FRAME,
                "acknowledgement cursor is invalid",
                related_message_id=message_id,
            )
        acknowledged_sequence = int(frame.acknowledgement.acknowledged_sequence)
    elif payload == "capability_snapshot":
        capability_names(
            frame.capability_snapshot.capabilities,
            allowed=frozenset(binding.capabilities),
        )
    elif payload == "diagnostic_result":
        request_id = _uuid(frame.diagnostic_result.request_id, "request_id")
        if len(frame.diagnostic_result.echo_payload) > MAX_DIAGNOSTIC_BYTES:
            raise FrameValidationError(
                common_pb2.ProtocolError.CODE_INVALID_FRAME,
                "diagnostic result is invalid",
                related_message_id=message_id,
            )
        _bounded_text(
            frame.diagnostic_result.runtime_version,
            "runtime_version",
            _MAX_RUNTIME_VERSION_CHARS,
        )
        if semantic_validation:
            expected = outstanding_diagnostics.get(request_id)
            if expected is None or bytes(frame.diagnostic_result.echo_payload) != expected:
                raise FrameValidationError(
                    common_pb2.ProtocolError.CODE_INVALID_FRAME,
                    "diagnostic result is invalid",
                    related_message_id=message_id,
                )
    elif payload == "runtime_event":
        if frame.runtime_event.kind not in _RUNTIME_EVENT_KINDS:
            raise FrameValidationError(
                common_pb2.ProtocolError.CODE_INVALID_FRAME,
                "runtime event kind is invalid",
                related_message_id=message_id,
            )
        detail = frame.runtime_event.safe_detail
        if (
            len(detail) > MAX_SAFE_DETAIL_CHARS
            or _CONTROL_CHARACTER.search(detail)
            or any(unicodedata.category(character).startswith("C") for character in detail)
        ):
            raise FrameValidationError(
                common_pb2.ProtocolError.CODE_INVALID_FRAME,
                "runtime event detail is invalid",
                related_message_id=message_id,
            )
    else:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "client frame payload is invalid",
            related_message_id=message_id,
        )
    return ValidatedClientFrame(
        frame_kind=payload,
        message_id=message_id,
        sequence=int(metadata.sequence),
        acknowledged_server_message_id=acknowledged_message_id,
        acknowledged_server_sequence=acknowledged_sequence,
        diagnostic_request_id=request_id,
        heartbeat_observed_at=heartbeat_observed_at,
    )


def acknowledgement_frame(
    *,
    binding_public_id: str,
    acknowledged_message_id: str,
    acknowledged_sequence: int,
) -> control_pb2.ServerFrame:
    return control_pb2.ServerFrame(
        acknowledgement=common_pb2.Acknowledgement(
            acknowledged_message_id=acknowledged_message_id,
            acknowledged_sequence=acknowledged_sequence,
            accepted_at=utc_timestamp(),
        )
    )


def protocol_error_frame(error: FrameValidationError) -> control_pb2.ServerFrame:
    return control_pb2.ServerFrame(
        protocol_error=common_pb2.ProtocolError(
            code=error.code,
            related_message_id=error.related_message_id,
            safe_message=error.safe_message,
        )
    )


def server_frame_from_outbox(row: ServerOutboxFrame) -> control_pb2.ServerFrame:
    frame = control_pb2.ServerFrame()
    try:
        frame.ParseFromString(row.serialized_frame)
    except DecodeError as error:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "stored server frame is invalid",
        ) from error
    if frame.WhichOneof("payload") not in {"diagnostic_request", "revoke_notice"}:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "stored server frame is invalid",
        )
    expected_metadata = common_pb2.FrameMetadata(
        binding_id=row.binding_public_id,
        message_id=row.message_id,
        sequence=row.sequence,
        sent_at=utc_timestamp(row.created_at),
    )
    if frame.HasField("metadata") and frame.metadata != expected_metadata:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "stored server frame identity is invalid",
        )
    frame.metadata.CopyFrom(expected_metadata)
    if frame.ByteSize() > MAX_CONTROL_FRAME_BYTES:
        raise FrameValidationError(
            common_pb2.ProtocolError.CODE_INVALID_FRAME,
            "stored server frame exceeds the maximum size",
        )
    return frame
