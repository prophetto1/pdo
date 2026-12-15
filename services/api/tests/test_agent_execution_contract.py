from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import asdict
from typing import cast

import pytest

from app.agent_execution import (
    AgentExecutionContext,
    AgentExecutionError,
    AgentInvocationRecord,
    AgentTextDeltaEvent,
    AgentTurnCompletedEvent,
    AgentTurnFailedEvent,
    AgentTurnRequest,
    AgentTurnStartedEvent,
    AuthorizedAgentExecution,
    PdoAgentExecutionFacade,
    assert_room_event_is_public,
)
from app.provider_execution import (
    DeterministicFakeProviderExecutionService,
    ProviderEvent,
    ProviderMessage,
    ProviderReadyEvent,
    ProviderToolCallEvent,
    ProviderTurnRequest,
)
from app.provider_resolution import (
    CredentialBrokerAuthorizationToken,
    ResolvedLlmExecutionPlan,
    ResolvedServiceRoleBinding,
)
from app.schemas.provider_connections import LlmTarget


ORG = "11111111-1111-1111-1111-111111111111"
OTHER_ORG = "33333333-3333-3333-3333-333333333333"
USER = "22222222-2222-2222-2222-222222222222"
PROJECT = "project-fixture"
AGENT = "agent-fixture"
SESSION = "session-fixture"
CONNECTION = "pc_0123456789abcdef0123456789abcdef"
TARGET = LlmTarget(
    capability="llm",
    provider_id="openai",
    model_id="gpt-5",
    variant_id="low",
)


def _plan() -> ResolvedLlmExecutionPlan:
    return ResolvedLlmExecutionPlan(
        organization_id=ORG,
        connection_public_id=CONNECTION,
        connection_version=3,
        target=TARGET,
        target_fingerprint="a" * 64,
        catalog_composition_revision="catalog-fixture-v1",
        descriptor_revision="descriptor-fixture-v1",
        adapter_id="opencode.http.openai",
        adapter_hash="b" * 64,
        runtime_revision="runtime-fixture-v1",
        runtime_profile_id=None,
        endpoint_profile_id="openai.official",
        auth_kind="api",
        readiness_verification_public_id="pv_0123456789abcdef0123456789abcdef",
        purpose="agent.invoke",
        harness_id="provider-chat",
        credential_authorization=CredentialBrokerAuthorizationToken("fixture"),
    )


class RecordingResolver:
    def __init__(self) -> None:
        self.plan = _plan()
        self.llm_calls = []
        self.role_calls = []

    def resolve_llm(self, context, request):
        self.llm_calls.append((context, request))
        return self.plan

    def resolve_service_role(self, context, role_id):
        self.role_calls.append((context, role_id))
        return ResolvedServiceRoleBinding(
            role_id="voice.response",
            capability="llm",
            definition_revision="voice.response:v1",
            assignment_version=7,
            behavior_profile_id="voice.concise-conversational.v1",
            behavior_settings={"max_output_tokens": 512},
            llm_plan=self.plan,
            speech_binding=None,
        )


class RecordingExecution:
    def __init__(self, chunks=("Hello", " there.")) -> None:
        self.delegate = DeterministicFakeProviderExecutionService(chunks)
        self.turns: list[ProviderTurnRequest] = []
        self.plans: list[ResolvedLlmExecutionPlan] = []

    async def stream(self, plan, turn):
        self.plans.append(plan)
        self.turns.append(turn)
        async for event in self.delegate.stream(plan, turn):
            yield event

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        await self.delegate.cancel(invocation_public_id, reason)


def _authorized(organization_id: str = ORG) -> AuthorizedAgentExecution:
    return AuthorizedAgentExecution(
        organization_id=organization_id,
        project_id=PROJECT,
        agent_public_id=AGENT,
        session_public_id=SESSION,
        harness_id="provider-chat",
        target=TARGET,
        connection_public_id=CONNECTION,
    )


def _ordinary_context(organization_id: str = ORG) -> AgentExecutionContext:
    return AgentExecutionContext(
        organization_id=organization_id,
        user_id=USER,
        project_id=PROJECT,
        mode="ordinary",
    )


def _voice_context(expected_version: int = 7) -> AgentExecutionContext:
    return AgentExecutionContext(
        organization_id=ORG,
        user_id=USER,
        project_id=PROJECT,
        mode="voice",
        execution_service_role_id="voice.response",
        voice_profile_public_id="vp_fixture",
        expected_service_role_assignment_version=expected_version,
    )


def _facade(*, context_authorized=True, cancellation_authorized=True):
    resolver = RecordingResolver()
    execution = RecordingExecution()
    records: list[AgentInvocationRecord] = []
    facade = PdoAgentExecutionFacade(
        resolver=cast(object, resolver),  # type: ignore[arg-type]
        provider_execution=execution,
        authorize_execution=lambda context, agent, session: (
            _authorized(context.organization_id) if context_authorized else None
        ),
        load_authorized_history=lambda authorized: (
            ProviderMessage(role="system", content="You are the PDO fixture."),
        ),
        record_invocation=records.append,
        authorize_cancellation=lambda context, invocation: cancellation_authorized,
    )
    return facade, resolver, execution, records


def test_facade_resolves_internal_plan_and_exposes_only_safe_room_events() -> None:
    facade, resolver, execution, records = _facade()

    async def scenario():
        return [
            event
            async for event in facade.stream_turn(
                _ordinary_context(),
                AGENT,
                SESSION,
                AgentTurnRequest(text="Hello PDO", idempotency_key="turn-1"),
            )
        ]

    events = asyncio.run(scenario())
    assert [event.type for event in events] == [
        "agent.turn.started",
        "agent.message.delta",
        "agent.message.delta",
        "agent.usage",
        "agent.turn.completed",
    ]
    assert isinstance(events[0], AgentTurnStartedEvent)
    assert isinstance(events[1], AgentTextDeltaEvent)
    assert isinstance(events[-1], AgentTurnCompletedEvent)
    assert events[-1].reason == "completed"
    for event in events:
        assert_room_event_is_public(event)
        assert "credential" not in repr(asdict(event)).casefold()
    assert len(resolver.llm_calls) == 1
    assert not resolver.role_calls
    assert execution.plans == [resolver.plan]
    assert execution.turns[0].messages[-1] == ProviderMessage(role="user", content="Hello PDO")
    assert len(records) == 1
    assert records[0].target_fingerprint == "a" * 64
    assert "credential" not in repr(records[0]).casefold()


def test_voice_handoff_fixture_exposes_speech_binding_and_only_safe_agent_events() -> None:
    from tests.provider_fakes import voice_provider_handoff_fixture

    handoff = voice_provider_handoff_fixture()
    assert handoff.speech_binding.target.capability == "stt"
    assert "credential_authorization=redacted" in repr(handoff.speech_binding)

    async def scenario():
        return [
            event
            async for event in handoff.agent_facade.stream_turn(
                handoff.execution_context,
                handoff.agent_public_id,
                handoff.session_public_id,
                AgentTurnRequest(text="Hello PDO", idempotency_key="voice-handoff-turn-1"),
            )
        ]

    events = asyncio.run(scenario())
    assert [event.type for event in events] == [
        "agent.turn.started",
        "agent.message.delta",
        "agent.message.delta",
        "agent.usage",
        "agent.turn.completed",
    ]
    for event in events:
        assert_room_event_is_public(event)
    assert handoff.invocation_records[0].service_role_id == "voice.response"


def test_voice_context_uses_only_fixed_voice_response_role_and_revision() -> None:
    facade, resolver, execution, records = _facade()

    async def scenario():
        return [
            event
            async for event in facade.stream_turn(
                _voice_context(),
                AGENT,
                SESSION,
                AgentTurnRequest(text="Answer quickly", idempotency_key="voice-turn-1"),
            )
        ]

    events = asyncio.run(scenario())
    assert events[-1].type == "agent.turn.completed"
    assert not resolver.llm_calls
    assert len(resolver.role_calls) == 1
    context, role_id = resolver.role_calls[0]
    assert role_id == "voice.response"
    assert context.expected_service_role_assignment_version == 7
    assert execution.turns[0].max_output_tokens == 512
    assert records[0].service_role_id == "voice.response"
    assert records[0].service_role_assignment_version == 7
    assert records[0].voice_profile_public_id == "vp_fixture"


def test_scope_mismatch_is_not_found_and_never_reaches_resolver() -> None:
    facade, resolver, _execution, records = _facade(context_authorized=False)

    async def scenario():
        return [
            event
            async for event in facade.stream_turn(
                _ordinary_context(OTHER_ORG),
                AGENT,
                SESSION,
                AgentTurnRequest(text="no", idempotency_key="turn-no"),
            )
        ]

    with pytest.raises(AgentExecutionError) as caught:
        asyncio.run(scenario())
    assert caught.value.code == "agent.execution_scope_not_found"
    assert not resolver.llm_calls
    assert not records


def test_facade_cancellation_is_authorized_and_event_driven() -> None:
    facade, _resolver, _execution, _records = _facade()

    async def scenario():
        stream = facade.stream_turn(
            _ordinary_context(),
            AGENT,
            SESSION,
            AgentTurnRequest(text="cancel", idempotency_key="turn-cancel"),
        )
        started = await anext(stream)
        await facade.cancel_turn(
            _ordinary_context(),
            started.invocation_public_id,
            "user_cancelled",
        )
        return started, [event async for event in stream]

    started, remaining = asyncio.run(scenario())
    assert isinstance(started, AgentTurnStartedEvent)
    assert len(remaining) == 1
    assert isinstance(remaining[0], AgentTurnCompletedEvent)
    assert remaining[0].reason == "cancelled"

    blocked, *_ = _facade(cancellation_authorized=False)
    with pytest.raises(AgentExecutionError) as caught:
        asyncio.run(blocked.cancel_turn(_ordinary_context(), "pi_unknown", "user_cancelled"))
    assert caught.value.code == "agent.invocation_not_found"


class ToolCallingExecution:
    def __init__(self) -> None:
        self.cancelled: list[tuple[str, str]] = []

    async def stream(
        self,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        del plan
        yield ProviderReadyEvent(turn.invocation_public_id, 0)
        yield ProviderToolCallEvent(
            turn.invocation_public_id,
            1,
            "call_1",
            "shell",
            '{"command":"no"}',
        )

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        self.cancelled.append((invocation_public_id, reason))


def test_conversational_provider_harness_rejects_unexpected_tool_calls() -> None:
    resolver = RecordingResolver()
    execution = ToolCallingExecution()
    records = []
    facade = PdoAgentExecutionFacade(
        resolver=cast(object, resolver),  # type: ignore[arg-type]
        provider_execution=execution,
        authorize_execution=lambda context, agent, session: _authorized(),
        load_authorized_history=lambda authorized: (),
        record_invocation=records.append,
        authorize_cancellation=lambda context, invocation: True,
    )

    async def scenario():
        return [
            event
            async for event in facade.stream_turn(
                _ordinary_context(),
                AGENT,
                SESSION,
                AgentTurnRequest(text="tool?", idempotency_key="turn-tool"),
            )
        ]

    events = asyncio.run(scenario())
    assert isinstance(events[0], AgentTurnStartedEvent)
    assert isinstance(events[-1], AgentTurnFailedEvent)
    assert events[-1].code == "agent.unsupported_harness_capability"
    assert execution.cancelled == [
        (events[0].invocation_public_id, "unsupported_harness_capability")
    ]


def test_browser_cannot_construct_a_voice_context_with_another_role() -> None:
    with pytest.raises(ValueError):
        AgentExecutionContext(
            organization_id=ORG,
            user_id=USER,
            project_id=PROJECT,
            mode="voice",
            execution_service_role_id="voice.synthesis",
            voice_profile_public_id="vp_fixture",
            expected_service_role_assignment_version=1,
        )
