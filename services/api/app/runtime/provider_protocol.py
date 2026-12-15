"""Strict decoder for the one-invocation PDO provider child protocol.

The Node runtime owns provider-specific HTTP/SSE parsing.  This module owns
the Python trust boundary: exact fields, byte/stream limits, ordering,
invocation identity, tool-call assembly, and secret-shaped output rejection.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from app.provider_execution import (
    MAX_DELTA_CHARS,
    MAX_STREAM_TEXT_CHARS,
    MAX_TOOL_ARGUMENT_CHARS,
    PROVIDER_EVENT_SCHEMA_VERSION,
    ProviderEvent,
    ProviderFinishEvent,
    ProviderProtocolError,
    ProviderProtocolViolationEvent,
    ProviderReadyEvent,
    ProviderReasoningDeltaEvent,
    ProviderSafeErrorEvent,
    ProviderTextDeltaEvent,
    ProviderToolCallEvent,
    ProviderUsageEvent,
)


MAX_PROVIDER_OUTPUT_LINE_BYTES = 1_048_576
MAX_PROVIDER_STDERR_BYTES = 64 * 1024
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_SAFE_ERROR = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")
_SECRET_SHAPED = re.compile(
    r"(?i)(?:authorization\s*:\s*(?:bearer|basic)\s+\S+|"
    r"cookie\s*:\s*\S+|(?:api[_-]?key|access[_-]?token|password|secret)\s*[:=]\s*\S+)"
)
_BASE_FIELDS = frozenset(
    {"schema_version", "invocation_public_id", "sequence", "type"}
)
_TERMINAL_TYPES = frozenset({"finish", "safe_error", "protocol_violation"})


def contains_secret_output(value: str, exact_secrets: Iterable[str] = ()) -> bool:
    """Return true for an exact active secret or a credential-shaped line."""

    return any(secret and secret in value for secret in exact_secrets) or bool(
        _SECRET_SHAPED.search(value)
    )


def _exact_fields(
    value: Mapping[str, Any],
    required: frozenset[str],
) -> None:
    if frozenset(value) != required:
        raise ProviderProtocolError("provider.protocol.invalid_event")


def _required_text(value: Mapping[str, Any], name: str, maximum: int) -> str:
    result = value.get(name)
    if not isinstance(result, str) or not result or len(result) > maximum:
        raise ProviderProtocolError("provider.protocol.invalid_event")
    return result


def _required_int(value: Mapping[str, Any], name: str, maximum: int) -> int:
    result = value.get(name)
    if type(result) is not int or not 0 <= result <= maximum:
        raise ProviderProtocolError("provider.protocol.invalid_event")
    return result


@dataclass(slots=True)
class _OpenToolCall:
    tool_name: str
    arguments: list[str]
    argument_chars: int = 0


class ProviderProtocolDecoder:
    """Decode raw Node events into the existing provider-independent union.

    Raw tool start/delta/end frames are validated at their wire sequence and
    collapse into one :class:`ProviderToolCallEvent`.  The projected event
    sequence is therefore independent from the raw wire sequence.
    """

    def __init__(
        self,
        invocation_public_id: str,
        *,
        exact_secrets: Iterable[str] = (),
    ) -> None:
        if _IDENTIFIER.fullmatch(invocation_public_id) is None:
            raise ValueError("provider invocation identity is invalid")
        self._invocation_public_id = invocation_public_id
        self._exact_secrets = tuple(secret for secret in exact_secrets if secret)
        self._next_wire_sequence = 0
        self._next_event_sequence = 0
        self._ready = False
        self._terminal = False
        self._stream_text_chars = 0
        self._open_tools: dict[str, _OpenToolCall] = {}

    @property
    def terminal(self) -> bool:
        return self._terminal

    @property
    def next_event_sequence(self) -> int:
        return self._next_event_sequence

    def accept_bytes(self, raw_line: bytes) -> tuple[ProviderEvent, ...]:
        if not raw_line or len(raw_line) > MAX_PROVIDER_OUTPUT_LINE_BYTES:
            raise ProviderProtocolError("provider.protocol.oversized_stream")
        try:
            text = raw_line.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ProviderProtocolError("provider.protocol.invalid_event") from error
        return self.accept_line(text.rstrip("\r\n"))

    def accept_line(self, line: str) -> tuple[ProviderEvent, ...]:
        if self._terminal:
            raise ProviderProtocolError("provider.protocol.event_after_terminal")
        if not line or len(line.encode("utf-8")) > MAX_PROVIDER_OUTPUT_LINE_BYTES:
            raise ProviderProtocolError("provider.protocol.oversized_stream")
        if contains_secret_output(line, self._exact_secrets):
            raise ProviderProtocolError("provider.protocol.secret_output")
        try:
            value = json.loads(line)
        except json.JSONDecodeError as error:
            raise ProviderProtocolError("provider.protocol.invalid_event") from error
        if not isinstance(value, dict):
            raise ProviderProtocolError("provider.protocol.invalid_event")
        event_type = value.get("type")
        if not isinstance(event_type, str):
            raise ProviderProtocolError("provider.protocol.invalid_event")
        self._validate_base(value, event_type)
        projected = self._project(value, event_type)
        self._next_wire_sequence += 1
        if event_type in _TERMINAL_TYPES:
            if self._open_tools:
                raise ProviderProtocolError("provider.protocol.invalid_order")
            self._terminal = True
        return projected

    def require_terminal(self) -> None:
        if not self._terminal:
            raise ProviderProtocolError("provider.protocol.terminal_required")

    def protocol_violation(self, code: str) -> ProviderProtocolViolationEvent:
        mapped = _protocol_violation_code(code)
        event = ProviderProtocolViolationEvent(
            self._invocation_public_id,
            self._next_event_sequence,
            mapped,
        )
        self._next_event_sequence += 1
        self._terminal = True
        return event

    def _validate_base(self, value: Mapping[str, Any], event_type: str) -> None:
        if value.get("schema_version") != PROVIDER_EVENT_SCHEMA_VERSION:
            raise ProviderProtocolError("provider.protocol.invalid_event")
        if value.get("invocation_public_id") != self._invocation_public_id:
            raise ProviderProtocolError("provider.protocol.invocation_mismatch")
        if value.get("sequence") != self._next_wire_sequence:
            raise ProviderProtocolError("provider.protocol.sequence_mismatch")
        if not self._ready and event_type != "ready":
            raise ProviderProtocolError("provider.protocol.ready_required")
        if self._ready and event_type == "ready":
            raise ProviderProtocolError("provider.protocol.duplicate_ready")
        self._ready = True

    def _project(
        self,
        value: Mapping[str, Any],
        event_type: str,
    ) -> tuple[ProviderEvent, ...]:
        sequence = self._next_event_sequence
        if event_type == "ready":
            _exact_fields(value, _BASE_FIELDS)
            event: ProviderEvent = ProviderReadyEvent(self._invocation_public_id, sequence)
        elif event_type in {"text_delta", "reasoning_delta"}:
            _exact_fields(value, _BASE_FIELDS | {"text"})
            text = _required_text(value, "text", MAX_DELTA_CHARS)
            self._stream_text_chars += len(text)
            if self._stream_text_chars > MAX_STREAM_TEXT_CHARS:
                raise ProviderProtocolError("provider.protocol.oversized_stream")
            event = (
                ProviderTextDeltaEvent(self._invocation_public_id, sequence, text)
                if event_type == "text_delta"
                else ProviderReasoningDeltaEvent(self._invocation_public_id, sequence, text)
            )
        elif event_type == "tool_call_start":
            _exact_fields(value, _BASE_FIELDS | {"call_public_id", "tool_name"})
            call_id = _required_text(value, "call_public_id", 256)
            tool_name = _required_text(value, "tool_name", 256)
            if (
                _IDENTIFIER.fullmatch(call_id) is None
                or _IDENTIFIER.fullmatch(tool_name) is None
                or call_id in self._open_tools
            ):
                raise ProviderProtocolError("provider.protocol.invalid_order")
            self._open_tools[call_id] = _OpenToolCall(tool_name, [])
            return ()
        elif event_type == "tool_call_delta":
            _exact_fields(value, _BASE_FIELDS | {"call_public_id", "arguments_delta"})
            call_id = _required_text(value, "call_public_id", 256)
            delta = _required_text(value, "arguments_delta", MAX_DELTA_CHARS)
            opened = self._open_tools.get(call_id)
            if opened is None:
                raise ProviderProtocolError("provider.protocol.invalid_order")
            opened.argument_chars += len(delta)
            if opened.argument_chars > MAX_TOOL_ARGUMENT_CHARS:
                raise ProviderProtocolError("provider.protocol.oversized_stream")
            opened.arguments.append(delta)
            return ()
        elif event_type == "tool_call_end":
            _exact_fields(value, _BASE_FIELDS | {"call_public_id"})
            call_id = _required_text(value, "call_public_id", 256)
            opened = self._open_tools.pop(call_id, None)
            if opened is None:
                raise ProviderProtocolError("provider.protocol.invalid_order")
            arguments = "".join(opened.arguments)
            if not arguments:
                arguments = "{}"
            try:
                event = ProviderToolCallEvent(
                    self._invocation_public_id,
                    sequence,
                    call_id,
                    opened.tool_name,
                    arguments,
                )
            except ValueError as error:
                raise ProviderProtocolError("provider.protocol.invalid_event") from error
        elif event_type == "tool_result":
            _exact_fields(value, _BASE_FIELDS | {"call_public_id", "tool_name"})
            raise ProviderProtocolError(
                "provider.protocol.unsupported_harness_capability"
            )
        elif event_type == "usage":
            _exact_fields(value, _BASE_FIELDS | {"input_tokens", "output_tokens"})
            event = ProviderUsageEvent(
                self._invocation_public_id,
                sequence,
                _required_int(value, "input_tokens", 100_000_000),
                _required_int(value, "output_tokens", 100_000_000),
            )
        elif event_type == "finish":
            _exact_fields(value, _BASE_FIELDS | {"reason"})
            reason = value.get("reason")
            if reason not in {"completed", "cancelled", "length"}:
                raise ProviderProtocolError("provider.protocol.invalid_event")
            event = ProviderFinishEvent(
                self._invocation_public_id,
                sequence,
                reason,
            )
        elif event_type == "safe_error":
            _exact_fields(value, _BASE_FIELDS | {"code", "retryable"})
            code = _required_text(value, "code", 128)
            retryable = value.get("retryable")
            if _SAFE_ERROR.fullmatch(code) is None or type(retryable) is not bool:
                raise ProviderProtocolError("provider.protocol.invalid_event")
            event = ProviderSafeErrorEvent(
                self._invocation_public_id,
                sequence,
                code,
                retryable,
            )
        elif event_type == "protocol_violation":
            _exact_fields(value, _BASE_FIELDS | {"code"})
            event = ProviderProtocolViolationEvent(
                self._invocation_public_id,
                sequence,
                _protocol_violation_code(_required_text(value, "code", 128)),
            )
        else:
            raise ProviderProtocolError("provider.protocol.invalid_event")
        self._next_event_sequence += 1
        return (event,)


def _protocol_violation_code(code: str) -> str:
    if code == "provider.protocol.unsupported_harness_capability":
        return code
    if "oversized" in code:
        return "provider.protocol.oversized_stream"
    if "order" in code or "tool" in code:
        return "provider.protocol.invalid_order"
    return "provider.protocol.invalid_event"

