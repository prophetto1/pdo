"""PDO-owned agent execution facade over provider-independent streams.

Voice and browser callers receive only :class:`AgentRoomEvent` values.  The
resolved provider plan remains inside this module and never crosses the facade
boundary.  Production persistence and authorization owners are injected so the
foundation fake cannot become a second session, agent, or room authority.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
import json
import re
import secrets
from typing import Literal, Mapping, Protocol, TypeAlias

from app.provider_execution import (
    ProviderEventValidator,
    ProviderExecutionService,
    ProviderFinishEvent,
    ProviderMessage,
    ProviderProtocolError,
    ProviderProtocolViolationEvent,
    ProviderReasoningDeltaEvent,
    ProviderReadyEvent,
    ProviderSafeErrorEvent,
    ProviderTextDeltaEvent,
    ProviderToolCallEvent,
    ProviderTurnRequest,
    ProviderUsageEvent,
)
from app.provider_resolution import (
    LlmResolutionRequest,
    ProviderConnectionResolver,
    ProviderResolutionError,
    ResolverContext,
    ResolvedLlmExecutionPlan,
)
from app.schemas.provider_connections import LlmTarget


AGENT_ROOM_EVENT_SCHEMA_VERSION = "pdo.agent-room-event.v1"
MAX_TURN_CHARS = 256_000
MAX_IDEMPOTENCY_KEY_CHARS = 200
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_SAFE_ERROR = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")


class AgentExecutionError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool = False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class AgentExecutionContext:
    organization_id: str
    user_id: str
    project_id: str
    mode: Literal["ordinary", "voice"]
    execution_service_role_id: str | None = None
    voice_profile_public_id: str | None = None
    expected_service_role_assignment_version: int | None = None

    def __post_init__(self) -> None:
        for value in (self.organization_id, self.user_id, self.project_id):
            if not value or len(value) > 255:
                raise ValueError("agent execution context is invalid")
        if self.mode == "voice":
            if (
                self.execution_service_role_id != "voice.response"
                or not self.voice_profile_public_id
                or self.expected_service_role_assignment_version is None
                or self.expected_service_role_assignment_version < 1
            ):
                raise ValueError("voice execution context is incomplete")
        elif any(
            value is not None
            for value in (
                self.execution_service_role_id,
                self.voice_profile_public_id,
                self.expected_service_role_assignment_version,
            )
        ):
            raise ValueError("ordinary execution cannot carry voice authority")


@dataclass(frozen=True, slots=True)
class AgentTurnRequest:
    text: str
    idempotency_key: str

    def __post_init__(self) -> None:
        if not self.text or len(self.text) > MAX_TURN_CHARS:
            raise ValueError("agent turn text length is invalid")
        if (
            not self.idempotency_key
            or len(self.idempotency_key) > MAX_IDEMPOTENCY_KEY_CHARS
            or _SAFE_ID.fullmatch(self.idempotency_key) is None
        ):
            raise ValueError("agent turn idempotency key is invalid")


@dataclass(frozen=True, slots=True)
class AuthorizedAgentExecution:
    organization_id: str
    project_id: str
    agent_public_id: str
    session_public_id: str
    harness_id: str
    target: LlmTarget
    connection_public_id: str


@dataclass(frozen=True, slots=True)
class AgentInvocationRecord:
    invocation_public_id: str
    organization_id: str
    project_id: str
    agent_public_id: str
    session_public_id: str
    user_id: str
    mode: Literal["ordinary", "voice"]
    harness_id: str
    service_role_id: str | None
    service_role_assignment_version: int | None
    voice_profile_public_id: str | None
    connection_public_id: str
    connection_version: int
    target_fingerprint: str
    catalog_composition_revision: str
    descriptor_revision: str
    adapter_id: str
    readiness_verification_public_id: str
    idempotency_key: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AgentTurnStartedEvent:
    invocation_public_id: str
    agent_public_id: str
    session_public_id: str
    sequence: int
    type: Literal["agent.turn.started"] = "agent.turn.started"
    schema_version: Literal["pdo.agent-room-event.v1"] = AGENT_ROOM_EVENT_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class AgentTextDeltaEvent:
    invocation_public_id: str
    agent_public_id: str
    session_public_id: str
    sequence: int
    text: str
    type: Literal["agent.message.delta"] = "agent.message.delta"
    schema_version: Literal["pdo.agent-room-event.v1"] = AGENT_ROOM_EVENT_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class AgentReasoningDeltaEvent:
    invocation_public_id: str
    agent_public_id: str
    session_public_id: str
    sequence: int
    text: str
    type: Literal["agent.reasoning.delta"] = "agent.reasoning.delta"
    schema_version: Literal["pdo.agent-room-event.v1"] = AGENT_ROOM_EVENT_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class AgentUsageEvent:
    invocation_public_id: str
    agent_public_id: str
    session_public_id: str
    sequence: int
    input_tokens: int
    output_tokens: int
    type: Literal["agent.usage"] = "agent.usage"
    schema_version: Literal["pdo.agent-room-event.v1"] = AGENT_ROOM_EVENT_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class AgentTurnCompletedEvent:
    invocation_public_id: str
    agent_public_id: str
    session_public_id: str
    sequence: int
    reason: Literal["completed", "cancelled", "length"]
    type: Literal["agent.turn.completed"] = "agent.turn.completed"
    schema_version: Literal["pdo.agent-room-event.v1"] = AGENT_ROOM_EVENT_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class AgentTurnFailedEvent:
    invocation_public_id: str
    agent_public_id: str
    session_public_id: str
    sequence: int
    code: str
    retryable: bool
    type: Literal["agent.turn.failed"] = "agent.turn.failed"
    schema_version: Literal["pdo.agent-room-event.v1"] = AGENT_ROOM_EVENT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if _SAFE_ERROR.fullmatch(self.code) is None:
            raise ValueError("agent execution error code is invalid")


AgentRoomEvent: TypeAlias = (
    AgentTurnStartedEvent
    | AgentTextDeltaEvent
    | AgentReasoningDeltaEvent
    | AgentUsageEvent
    | AgentTurnCompletedEvent
    | AgentTurnFailedEvent
)


def agent_room_event_dict(event: AgentRoomEvent) -> dict[str, object]:
    return asdict(event)


class AgentExecutionFacade(Protocol):
    def stream_turn(
        self,
        context: AgentExecutionContext,
        agent_public_id: str,
        session_public_id: str,
        turn: AgentTurnRequest,
    ) -> AsyncIterator[AgentRoomEvent]: ...

    async def cancel_turn(
        self,
        context: AgentExecutionContext,
        invocation_public_id: str,
        reason: str,
    ) -> None: ...


AuthorizeExecution = Callable[
    [AgentExecutionContext, str, str],
    AuthorizedAgentExecution | None,
]
LoadHistory = Callable[
    [AuthorizedAgentExecution],
    Sequence[ProviderMessage],
]
RecordInvocation = Callable[[AgentInvocationRecord], None]
AuthorizeCancellation = Callable[[AgentExecutionContext, str], bool]


class PdoAgentExecutionFacade:
    """The only agent/model seam exposed to Pipecat and application callers."""

    def __init__(
        self,
        *,
        resolver: ProviderConnectionResolver,
        provider_execution: ProviderExecutionService,
        authorize_execution: AuthorizeExecution,
        load_authorized_history: LoadHistory,
        record_invocation: RecordInvocation,
        authorize_cancellation: AuthorizeCancellation,
    ) -> None:
        self._resolver = resolver
        self._provider_execution = provider_execution
        self._authorize_execution = authorize_execution
        self._load_authorized_history = load_authorized_history
        self._record_invocation = record_invocation
        self._authorize_cancellation = authorize_cancellation

    async def stream_turn(
        self,
        context: AgentExecutionContext,
        agent_public_id: str,
        session_public_id: str,
        turn: AgentTurnRequest,
    ) -> AsyncIterator[AgentRoomEvent]:
        authorized = self._authorize_execution(context, agent_public_id, session_public_id)
        self._validate_authorized(context, agent_public_id, session_public_id, authorized)
        assert authorized is not None

        history = tuple(self._load_authorized_history(authorized))
        messages = (*history, ProviderMessage(role="user", content=turn.text))
        if context.mode == "voice":
            resolver_context = ResolverContext(
                organization_id=context.organization_id,
                user_id=context.user_id,
                project_id=context.project_id,
                agent_public_id=agent_public_id,
                session_public_id=session_public_id,
                purpose="voice.execute",
                harness_id=authorized.harness_id,
                expected_service_role_assignment_version=(
                    context.expected_service_role_assignment_version
                ),
            )
            role_id = context.execution_service_role_id
            assert role_id == "voice.response"
            role_binding = self._resolver.resolve_service_role(resolver_context, role_id)
            plan = role_binding.llm_plan
            if plan is None:
                raise AgentExecutionError("agent.voice_role_is_not_llm")
            assignment_version = role_binding.assignment_version
            max_output_tokens = self._voice_max_output_tokens(role_binding.behavior_settings)
        else:
            resolver_context = ResolverContext(
                organization_id=context.organization_id,
                user_id=context.user_id,
                project_id=context.project_id,
                agent_public_id=agent_public_id,
                session_public_id=session_public_id,
                purpose="agent.invoke",
                harness_id=authorized.harness_id,
            )
            plan = self._resolver.resolve_llm(
                resolver_context,
                LlmResolutionRequest(
                    target=authorized.target,
                    connection_public_id=authorized.connection_public_id,
                ),
            )
            role_id = None
            assignment_version = None
            max_output_tokens = 1024

        invocation_public_id = f"pi_{secrets.token_hex(16)}"
        self._record_invocation(
            self._invocation_record(
                invocation_public_id=invocation_public_id,
                context=context,
                authorized=authorized,
                plan=plan,
                turn=turn,
                role_id=role_id,
                assignment_version=assignment_version,
            )
        )
        provider_turn = ProviderTurnRequest(
            invocation_public_id=invocation_public_id,
            messages=messages,
            max_output_tokens=max_output_tokens,
        )
        provider_validator = ProviderEventValidator(invocation_public_id)
        room_sequence = 0
        try:
            async for event in self._provider_execution.stream(plan, provider_turn):
                provider_validator.accept(event)
                room_event = self._project_event(
                    event,
                    agent_public_id=agent_public_id,
                    session_public_id=session_public_id,
                    room_sequence=room_sequence,
                )
                if room_event is not None:
                    yield room_event
                    room_sequence += 1
                if isinstance(event, ProviderToolCallEvent):
                    await self._provider_execution.cancel(
                        invocation_public_id,
                        "unsupported_harness_capability",
                    )
                    yield AgentTurnFailedEvent(
                        invocation_public_id,
                        agent_public_id,
                        session_public_id,
                        room_sequence,
                        "agent.unsupported_harness_capability",
                        False,
                    )
                    return
            provider_validator.require_terminal()
        except ProviderResolutionError:
            raise
        except ProviderProtocolError:
            yield AgentTurnFailedEvent(
                invocation_public_id,
                agent_public_id,
                session_public_id,
                room_sequence,
                "agent.provider_protocol_violation",
                False,
            )

    async def cancel_turn(
        self,
        context: AgentExecutionContext,
        invocation_public_id: str,
        reason: str,
    ) -> None:
        if _SAFE_ID.fullmatch(invocation_public_id) is None:
            raise AgentExecutionError("agent.invocation_not_found")
        if _SAFE_ERROR.fullmatch(reason) is None:
            raise ValueError("agent cancellation reason is invalid")
        if not self._authorize_cancellation(context, invocation_public_id):
            raise AgentExecutionError("agent.invocation_not_found")
        await self._provider_execution.cancel(invocation_public_id, reason)

    @staticmethod
    def _validate_authorized(
        context: AgentExecutionContext,
        agent_public_id: str,
        session_public_id: str,
        authorized: AuthorizedAgentExecution | None,
    ) -> None:
        if (
            authorized is None
            or authorized.organization_id != context.organization_id
            or authorized.project_id != context.project_id
            or authorized.agent_public_id != agent_public_id
            or authorized.session_public_id != session_public_id
        ):
            raise AgentExecutionError("agent.execution_scope_not_found")

    @staticmethod
    def _voice_max_output_tokens(settings: Mapping[str, object]) -> int:
        value = settings.get("max_output_tokens", 512)
        if type(value) is not int or not 64 <= value <= 2048:
            raise AgentExecutionError("agent.voice_role_settings_invalid")
        return value

    @staticmethod
    def _invocation_record(
        *,
        invocation_public_id: str,
        context: AgentExecutionContext,
        authorized: AuthorizedAgentExecution,
        plan: ResolvedLlmExecutionPlan,
        turn: AgentTurnRequest,
        role_id: str | None,
        assignment_version: int | None,
    ) -> AgentInvocationRecord:
        return AgentInvocationRecord(
            invocation_public_id=invocation_public_id,
            organization_id=context.organization_id,
            project_id=context.project_id,
            agent_public_id=authorized.agent_public_id,
            session_public_id=authorized.session_public_id,
            user_id=context.user_id,
            mode=context.mode,
            harness_id=authorized.harness_id,
            service_role_id=role_id,
            service_role_assignment_version=assignment_version,
            voice_profile_public_id=context.voice_profile_public_id,
            connection_public_id=plan.connection_public_id,
            connection_version=plan.connection_version,
            target_fingerprint=plan.target_fingerprint,
            catalog_composition_revision=plan.catalog_composition_revision,
            descriptor_revision=plan.descriptor_revision,
            adapter_id=plan.adapter_id,
            readiness_verification_public_id=(plan.readiness_verification_public_id),
            idempotency_key=turn.idempotency_key,
            created_at=datetime.now(UTC),
        )

    @staticmethod
    def _project_event(
        event,
        *,
        agent_public_id: str,
        session_public_id: str,
        room_sequence: int,
    ) -> AgentRoomEvent | None:
        common = (
            event.invocation_public_id,
            agent_public_id,
            session_public_id,
            room_sequence,
        )
        if isinstance(event, ProviderReadyEvent):
            return AgentTurnStartedEvent(*common)
        if isinstance(event, ProviderTextDeltaEvent):
            return AgentTextDeltaEvent(*common, event.text)
        if isinstance(event, ProviderReasoningDeltaEvent):
            return AgentReasoningDeltaEvent(*common, event.text)
        if isinstance(event, ProviderUsageEvent):
            return AgentUsageEvent(
                *common,
                event.input_tokens,
                event.output_tokens,
            )
        if isinstance(event, ProviderFinishEvent):
            return AgentTurnCompletedEvent(*common, event.reason)
        if isinstance(event, ProviderSafeErrorEvent):
            return AgentTurnFailedEvent(*common, event.code, event.retryable)
        if isinstance(event, ProviderProtocolViolationEvent):
            return AgentTurnFailedEvent(
                *common,
                "agent.provider_protocol_violation",
                False,
            )
        if isinstance(event, ProviderToolCallEvent):
            return None
        raise ProviderProtocolError("provider.protocol.invalid_event")


def assert_room_event_is_public(event: AgentRoomEvent) -> None:
    """Contract assertion used by bridge tests to guard private-plan leakage."""

    encoded = json.dumps(agent_room_event_dict(event), separators=(",", ":"))
    forbidden = (
        "credential_authorization",
        "runtime_profile_id",
        "endpoint_profile_id",
        "auth_kind",
    )
    if any(token in encoded for token in forbidden):
        raise AgentExecutionError("agent.private_binding_leaked")
