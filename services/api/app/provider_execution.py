"""Finite provider-independent stream events and deterministic fake execution.

The production Node bridge emits this exact event union. The fake
implementation is intentionally network-free and accepts no credential broker;
it exists for deterministic PDO and voice integration tests without becoming
production provider authority.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import asdict, dataclass
import json
import re
from typing import Literal, Protocol, TypeAlias

from app.provider_resolution import ResolvedLlmExecutionPlan


PROVIDER_EVENT_SCHEMA_VERSION = "pdo.provider-event.v1"
MAX_MESSAGE_CHARS = 256_000
MAX_MESSAGES = 512
MAX_DELTA_CHARS = 32_768
MAX_STREAM_TEXT_CHARS = 2_000_000
MAX_TOOL_ARGUMENT_CHARS = 256_000
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_SAFE_ERROR = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")


class ProviderExecutionError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ProviderProtocolError(ProviderExecutionError):
    pass


@dataclass(frozen=True, slots=True)
class ProviderMessage:
    role: Literal["system", "user", "assistant"]
    content: str

    def __post_init__(self) -> None:
        if not self.content or len(self.content) > MAX_MESSAGE_CHARS:
            raise ValueError("provider message length is invalid")


@dataclass(frozen=True, slots=True)
class ProviderTurnRequest:
    invocation_public_id: str
    messages: tuple[ProviderMessage, ...]
    max_output_tokens: int = 1024

    def __post_init__(self) -> None:
        if _IDENTIFIER.fullmatch(self.invocation_public_id) is None:
            raise ValueError("provider invocation identity is invalid")
        if not self.messages or len(self.messages) > MAX_MESSAGES:
            raise ValueError("provider message count is invalid")
        if not 1 <= self.max_output_tokens <= 131_072:
            raise ValueError("provider output token limit is invalid")


@dataclass(frozen=True, slots=True)
class ProviderReadyEvent:
    invocation_public_id: str
    sequence: int
    type: Literal["ready"] = "ready"
    schema_version: Literal["pdo.provider-event.v1"] = PROVIDER_EVENT_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class ProviderTextDeltaEvent:
    invocation_public_id: str
    sequence: int
    text: str
    type: Literal["text_delta"] = "text_delta"
    schema_version: Literal["pdo.provider-event.v1"] = PROVIDER_EVENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not self.text or len(self.text) > MAX_DELTA_CHARS:
            raise ValueError("provider text delta length is invalid")


@dataclass(frozen=True, slots=True)
class ProviderReasoningDeltaEvent:
    invocation_public_id: str
    sequence: int
    text: str
    type: Literal["reasoning_delta"] = "reasoning_delta"
    schema_version: Literal["pdo.provider-event.v1"] = PROVIDER_EVENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not self.text or len(self.text) > MAX_DELTA_CHARS:
            raise ValueError("provider reasoning delta length is invalid")


@dataclass(frozen=True, slots=True)
class ProviderToolCallEvent:
    invocation_public_id: str
    sequence: int
    call_public_id: str
    tool_name: str
    arguments_json: str
    type: Literal["tool_call"] = "tool_call"
    schema_version: Literal["pdo.provider-event.v1"] = PROVIDER_EVENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if _IDENTIFIER.fullmatch(self.call_public_id) is None:
            raise ValueError("provider tool-call identity is invalid")
        if _IDENTIFIER.fullmatch(self.tool_name) is None:
            raise ValueError("provider tool name is invalid")
        if not self.arguments_json or len(self.arguments_json) > MAX_TOOL_ARGUMENT_CHARS:
            raise ValueError("provider tool arguments length is invalid")
        try:
            arguments = json.loads(self.arguments_json)
        except json.JSONDecodeError as error:
            raise ValueError("provider tool arguments are not valid JSON") from error
        if not isinstance(arguments, dict):
            raise ValueError("provider tool arguments must be an object")


@dataclass(frozen=True, slots=True)
class ProviderUsageEvent:
    invocation_public_id: str
    sequence: int
    input_tokens: int
    output_tokens: int
    type: Literal["usage"] = "usage"
    schema_version: Literal["pdo.provider-event.v1"] = PROVIDER_EVENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if (
            type(self.input_tokens) is not int
            or type(self.output_tokens) is not int
            or not 0 <= self.input_tokens <= 100_000_000
            or not 0 <= self.output_tokens <= 100_000_000
        ):
            raise ValueError("provider usage is invalid")


@dataclass(frozen=True, slots=True)
class ProviderFinishEvent:
    invocation_public_id: str
    sequence: int
    reason: Literal["completed", "cancelled", "length"]
    type: Literal["finish"] = "finish"
    schema_version: Literal["pdo.provider-event.v1"] = PROVIDER_EVENT_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class ProviderSafeErrorEvent:
    invocation_public_id: str
    sequence: int
    code: str
    retryable: bool
    type: Literal["safe_error"] = "safe_error"
    schema_version: Literal["pdo.provider-event.v1"] = PROVIDER_EVENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if _SAFE_ERROR.fullmatch(self.code) is None:
            raise ValueError("provider safe error code is invalid")


@dataclass(frozen=True, slots=True)
class ProviderProtocolViolationEvent:
    invocation_public_id: str
    sequence: int
    code: Literal[
        "provider.protocol.invalid_event",
        "provider.protocol.invalid_order",
        "provider.protocol.oversized_stream",
        "provider.protocol.unsupported_harness_capability",
    ]
    type: Literal["protocol_violation"] = "protocol_violation"
    schema_version: Literal["pdo.provider-event.v1"] = PROVIDER_EVENT_SCHEMA_VERSION


ProviderEvent: TypeAlias = (
    ProviderReadyEvent
    | ProviderTextDeltaEvent
    | ProviderReasoningDeltaEvent
    | ProviderToolCallEvent
    | ProviderUsageEvent
    | ProviderFinishEvent
    | ProviderSafeErrorEvent
    | ProviderProtocolViolationEvent
)

_TERMINAL_TYPES = frozenset({"finish", "safe_error", "protocol_violation"})


class ProviderEventValidator:
    """Fail-closed sequence validator shared by fake and real adapters."""

    def __init__(self, invocation_public_id: str) -> None:
        self._invocation_public_id = invocation_public_id
        self._next_sequence = 0
        self._ready = False
        self._terminal = False
        self._stream_text_chars = 0

    @property
    def terminal(self) -> bool:
        return self._terminal

    def accept(self, event: ProviderEvent) -> ProviderEvent:
        if self._terminal:
            raise ProviderProtocolError("provider.protocol.event_after_terminal")
        if event.invocation_public_id != self._invocation_public_id:
            raise ProviderProtocolError("provider.protocol.invocation_mismatch")
        if event.sequence != self._next_sequence:
            raise ProviderProtocolError("provider.protocol.sequence_mismatch")
        if not self._ready and event.type != "ready":
            raise ProviderProtocolError("provider.protocol.ready_required")
        if self._ready and event.type == "ready":
            raise ProviderProtocolError("provider.protocol.duplicate_ready")
        if isinstance(event, ProviderTextDeltaEvent | ProviderReasoningDeltaEvent):
            self._stream_text_chars += len(event.text)
            if self._stream_text_chars > MAX_STREAM_TEXT_CHARS:
                raise ProviderProtocolError("provider.protocol.oversized_stream")
        self._ready = True
        self._next_sequence += 1
        self._terminal = event.type in _TERMINAL_TYPES
        return event

    def require_terminal(self) -> None:
        if not self._terminal:
            raise ProviderProtocolError("provider.protocol.terminal_required")


def provider_event_dict(event: ProviderEvent) -> dict[str, object]:
    """Return the versioned safe wire form; private plans never enter it."""

    return asdict(event)


class ProviderExecutionService(Protocol):
    def stream(
        self,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]: ...

    async def cancel(self, invocation_public_id: str, reason: str) -> None: ...


@dataclass(slots=True)
class _FakeInvocation:
    cancelled: asyncio.Event
    cancel_reason: str | None = None


class DeterministicFakeProviderExecutionService:
    """Injected test/development stream; never registered as production authority."""

    def __init__(
        self,
        response_chunks: Sequence[str] = ("PDO ", "fake response."),
        *,
        usage: Mapping[str, int] | None = None,
    ) -> None:
        chunks = tuple(response_chunks)
        if not chunks:
            raise ValueError("fake provider response requires at least one chunk")
        for chunk in chunks:
            if not chunk or len(chunk) > MAX_DELTA_CHARS:
                raise ValueError("fake provider response chunk is invalid")
        usage_values = dict(usage or {"input_tokens": 4, "output_tokens": 4})
        self._usage = ProviderUsageEvent(
            invocation_public_id="fixture",
            sequence=0,
            input_tokens=usage_values.get("input_tokens", -1),
            output_tokens=usage_values.get("output_tokens", -1),
        )
        self._response_chunks = chunks
        self._active: dict[str, _FakeInvocation] = {}
        self._lock = asyncio.Lock()

    async def stream(
        self,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        del plan
        invocation = _FakeInvocation(cancelled=asyncio.Event())
        async with self._lock:
            if turn.invocation_public_id in self._active:
                raise ProviderExecutionError("provider.invocation_already_active")
            self._active[turn.invocation_public_id] = invocation

        validator = ProviderEventValidator(turn.invocation_public_id)
        sequence = 0
        try:
            yield validator.accept(ProviderReadyEvent(turn.invocation_public_id, sequence))
            sequence += 1
            for chunk in self._response_chunks:
                if invocation.cancelled.is_set():
                    yield validator.accept(
                        ProviderFinishEvent(
                            turn.invocation_public_id,
                            sequence,
                            "cancelled",
                        )
                    )
                    validator.require_terminal()
                    return
                yield validator.accept(
                    ProviderTextDeltaEvent(
                        turn.invocation_public_id,
                        sequence,
                        chunk,
                    )
                )
                sequence += 1
            if invocation.cancelled.is_set():
                yield validator.accept(
                    ProviderFinishEvent(
                        turn.invocation_public_id,
                        sequence,
                        "cancelled",
                    )
                )
                validator.require_terminal()
                return
            yield validator.accept(
                ProviderUsageEvent(
                    turn.invocation_public_id,
                    sequence,
                    self._usage.input_tokens,
                    self._usage.output_tokens,
                )
            )
            sequence += 1
            if invocation.cancelled.is_set():
                reason: Literal["completed", "cancelled"] = "cancelled"
            else:
                reason = "completed"
            yield validator.accept(ProviderFinishEvent(turn.invocation_public_id, sequence, reason))
            validator.require_terminal()
        finally:
            async with self._lock:
                self._active.pop(turn.invocation_public_id, None)

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        if _SAFE_ERROR.fullmatch(reason) is None:
            raise ValueError("provider cancellation reason is invalid")
        async with self._lock:
            invocation = self._active.get(invocation_public_id)
            if invocation is None:
                return
            invocation.cancel_reason = reason
            invocation.cancelled.set()
