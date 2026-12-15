from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.agent_execution import AgentInvocationRecord
from app.pdo_repository import (
    agent_manifest_sha256,
    provision_agent_bundle,
    update_agent_bundle_runtime_binding,
)
from app.provider_execution import (
    DeterministicFakeProviderExecutionService,
    ProviderEvent,
    ProviderFinishEvent,
    ProviderReadyEvent,
    ProviderSafeErrorEvent,
    ProviderTextDeltaEvent,
    ProviderTurnRequest,
)
from app.provider_resolution import ResolvedLlmExecutionPlan
from app.runtime.provider_chat_runner import ProviderChatRunner, ProviderChatRunnerError
from app.schemas.provider_connections import LlmTarget
from tests.provider_fakes import ORG, OWNER, PROJECT, ProviderApiFixture


AGENT = "agent-provider-chat"
SESSION = "rt_0123456789abcdef0123456789abcdef"
CHAT = "chat-provider-fixture"
CONNECTION = "pc_0123456789abcdef0123456789abcdef"
TARGET = LlmTarget(
    capability="llm",
    provider_id="openai",
    model_id="gpt-5",
    variant_id="low",
)


class _RepositoryStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def resolve_attached_repository(self, **_scope):
        return {
            "repository_root": str(self.root),
            "repository_id": "repository-fixture",
            "repository_attachment_id": "attachment-fixture",
        }


class _DefinitionStore:
    def __init__(self, manifest_sha256: str) -> None:
        self.manifest_sha256 = manifest_sha256

    def get_by_public_id(self, **_scope):
        return {
            "public_id": AGENT,
            "manifest_sha256": self.manifest_sha256,
        }


class _MessageStore:
    def __init__(self) -> None:
        self.rows = [
            {"sender": OWNER, "text": "Earlier question.", "channel": "general"},
            {"sender": AGENT, "text": "Earlier answer.", "channel": "general"},
            {"sender": OWNER, "text": "Current question.", "channel": "general"},
        ]

    def get_recent(self, chat_session_id: str, *, count: int, channel: str):
        assert chat_session_id == CHAT
        assert count == 41
        return [row for row in self.rows if row["channel"] == channel][-count:]


class _QueueStore:
    def __init__(self, *, acknowledge: bool = True) -> None:
        self.acknowledge = acknowledge
        self.acked: list[str] = []

    def ack(self, delivery_id: str, **scope) -> bool:
        assert scope == {
            "agent_name": AGENT,
            "organization_id": ORG,
            "chat_session_id": CHAT,
        }
        if self.acknowledge:
            self.acked.append(delivery_id)
        return self.acknowledge


class _RecordingExecution:
    def __init__(self) -> None:
        self.delegate = DeterministicFakeProviderExecutionService(("Hello", " from PDO."))
        self.plans: list[ResolvedLlmExecutionPlan] = []
        self.turns: list[ProviderTurnRequest] = []

    async def stream(
        self,
        plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        self.plans.append(plan)
        self.turns.append(turn)
        async for event in self.delegate.stream(plan, turn):
            yield event

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        await self.delegate.cancel(invocation_public_id, reason)


class _BlockingExecution:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.cancel_calls: list[tuple[str, str]] = []

    async def stream(
        self,
        _plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        self.started.set()
        yield ProviderReadyEvent(turn.invocation_public_id, 0)
        await self.cancelled.wait()
        yield ProviderFinishEvent(turn.invocation_public_id, 1, "cancelled")

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        self.cancel_calls.append((invocation_public_id, reason))
        self.cancelled.set()


class _FailureExecution:
    def __init__(self) -> None:
        self.cancel_calls: list[tuple[str, str]] = []

    async def stream(
        self,
        _plan: ResolvedLlmExecutionPlan,
        turn: ProviderTurnRequest,
    ) -> AsyncIterator[ProviderEvent]:
        invocation = turn.invocation_public_id
        yield ProviderReadyEvent(invocation, 0)
        yield ProviderTextDeltaEvent(invocation, 1, "partial output")
        yield ProviderSafeErrorEvent(invocation, 2, "provider.rate_limited", True)

    async def cancel(self, invocation_public_id: str, reason: str) -> None:
        self.cancel_calls.append((invocation_public_id, reason))



def _runtime() -> dict[str, str]:
    return {
        "public_id": SESSION,
        "organization_id": ORG,
        "project_id": PROJECT,
        "repository_id": "repository-fixture",
        "repository_attachment_id": "attachment-fixture",
        "chat_session_id": CHAT,
        "actor_id": AGENT,
        "created_by_user_id": OWNER,
        "harness_profile_id": "provider-chat",
    }


def _fixture(tmp_path: Path, *, execution=None):
    repository = tmp_path / "project"
    repository.mkdir()
    bundle = provision_agent_bundle(
        repository,
        organization_public_id="org_fixture",
        project_public_id=PROJECT,
        agent_id=AGENT,
        name="provider-chat",
        label="Provider Chat",
        description="Provider runner fixture",
        provider="openai",
        model="gpt-5",
        variant_id="low",
        connection_id=CONNECTION,
        connection_kind="api",
        harness_id="provider-chat",
        cli_base="provider-runtime",
        launch_profile_id="agent.provider-runtime",
        transport="console",
        lifecycle_state="published",
        instruction_text="Follow the persisted PDO instructions.",
    )
    provider = ProviderApiFixture()
    connection = provider.create_connected_connection(TARGET, public_id=CONNECTION)
    provider.enable_and_verify(connection, TARGET, voice=False)
    events = []
    replies: list[tuple[str, str]] = []
    invocations: list[AgentInvocationRecord] = []
    queue = _QueueStore()
    provider_execution = execution or _RecordingExecution()

    async def emit(_runtime, event) -> None:
        events.append(event)

    async def persist(_runtime, text: str, channel: str) -> None:
        replies.append((text, channel))

    runner = ProviderChatRunner(
        runtime=_runtime(),
        organization_public_id="org_fixture",
        project_public_id=PROJECT,
        repository_root=repository,
        resolver=provider.resolver,
        provider_execution=provider_execution,
        repository_store=_RepositoryStore(repository),
        agent_definition_store=_DefinitionStore(agent_manifest_sha256(bundle)),
        message_store=_MessageStore(),
        queue_store=queue,
        emit_event=emit,
        persist_reply=persist,
        persist_user_turn=persist,
        record_invocation=invocations.append,
    )
    return runner, provider_execution, queue, events, replies, invocations


def _delivery(delivery_id: str = "delivery-1", *, channel: str = "general") -> dict[str, object]:
    return {
        "id": delivery_id,
        "organization_id": ORG,
        "chat_session_id": CHAT,
        "agent_name": AGENT,
        "channel": channel,
        "payload": {"sender": OWNER, "text": "Current question."},
    }


def test_provider_chat_runner_streams_persists_and_acks_exact_delivery(tmp_path: Path) -> None:
    runner, execution, queue, events, replies, invocations = _fixture(tmp_path)

    assert asyncio.run(runner.handle_delivery(_delivery())) is True

    assert [event.type for event in events] == [
        "agent.turn.started",
        "agent.message.delta",
        "agent.message.delta",
        "agent.usage",
        "agent.turn.completed",
    ]
    assert replies == [("Hello from PDO.", "general")]
    assert queue.acked == ["delivery-1"]
    assert len(invocations) == 1
    assert execution.turns[0].messages[0].content == "Follow the persisted PDO instructions."
    assert [(item.role, item.content) for item in execution.turns[0].messages[1:]] == [
        ("user", "Earlier question."),
        ("assistant", "Earlier answer."),
        ("user", "Current question."),
    ]
    assert execution.turns[0].messages.count(execution.turns[0].messages[-1]) == 1


def test_provider_chat_runner_leaves_stale_authority_delivery_replayable(tmp_path: Path) -> None:
    runner, _execution, queue, events, replies, _invocations = _fixture(tmp_path)
    runner._agent_definitions = _DefinitionStore("0" * 64)

    with pytest.raises(ProviderChatRunnerError, match="provider.agent_authority_stale"):
        asyncio.run(runner.handle_delivery(_delivery()))

    assert queue.acked == []
    assert events == []
    assert replies == []


def test_provider_chat_runner_keeps_captured_binding_until_next_launch(tmp_path: Path) -> None:
    runner, execution, queue, events, replies, _invocations = _fixture(tmp_path)

    assert asyncio.run(runner.handle_delivery(_delivery("delivery-before-update"))) is True
    original_plan = execution.plans[-1]
    captured = runner._captured_bundle
    updated = update_agent_bundle_runtime_binding(
        tmp_path / "project",
        organization_public_id="org_fixture",
        project_public_id=PROJECT,
        agent_id=AGENT,
        expected_manifest_sha256=agent_manifest_sha256(captured),
        provider="openai",
        connection_id="pc_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        connection_kind="api",
        model="gpt-5.4",
        variant_id=None,
        harness_id="provider-chat",
    )
    runner._agent_definitions.manifest_sha256 = agent_manifest_sha256(updated)

    assert asyncio.run(runner.handle_delivery(_delivery("delivery-after-update"))) is True
    pending_plan = execution.plans[-1]

    assert original_plan.connection_public_id == CONNECTION
    assert original_plan.target == TARGET
    assert pending_plan.connection_public_id == CONNECTION
    assert pending_plan.target == TARGET
    assert queue.acked == ["delivery-before-update", "delivery-after-update"]
    assert len(replies) == 2
    assert events[-1].type == "agent.turn.completed"


def test_provider_chat_runner_shutdown_cancels_active_turn_and_waits_for_cleanup(
    tmp_path: Path,
) -> None:
    async def scenario() -> tuple:
        execution = _BlockingExecution()
        runner, _service, queue, events, replies, _invocations = _fixture(
            tmp_path,
            execution=execution,
        )
        delivery = asyncio.create_task(runner.handle_delivery(_delivery()))
        await asyncio.wait_for(execution.started.wait(), timeout=2)
        while not any(event.type == "agent.turn.started" for event in events):
            await asyncio.sleep(0)
        await asyncio.wait_for(runner.shutdown(), timeout=2)
        handled = await asyncio.wait_for(delivery, timeout=2)
        return execution, queue, events, replies, handled, runner

    execution, queue, events, replies, handled, runner = asyncio.run(scenario())
    assert handled is True
    assert execution.cancel_calls and execution.cancel_calls[0][1] == "shutdown"
    assert events[-1].type == "agent.turn.completed"
    assert events[-1].reason == "cancelled"
    assert queue.acked == ["delivery-1"]
    assert replies == []
    assert asyncio.run(runner.handle_delivery(_delivery("delivery-2"))) is False


def test_provider_chat_runner_does_not_ack_when_exact_ack_is_rejected(tmp_path: Path) -> None:
    runner, _execution, queue, _events, replies, _invocations = _fixture(tmp_path)
    queue.acknowledge = False

    with pytest.raises(ProviderChatRunnerError, match="provider.delivery_ack_failed"):
        asyncio.run(runner.handle_delivery(_delivery()))

    assert replies == [("Hello from PDO.", "general")]
    assert queue.acked == []


def test_provider_chat_runner_marks_routine_delivery_and_only_completes_success(tmp_path: Path) -> None:
    runner, _execution, queue, _events, replies, _invocations = _fixture(tmp_path)
    marked: list[tuple[str, str]] = []
    completed: list[tuple[str, str, str]] = []

    async def mark(runtime, delivery_id):
        marked.append((runtime["actor_id"], delivery_id))

    async def persist_with_delivery(_runtime, text, channel, delivery_id):
        completed.append((text, channel, delivery_id))

    runner._mark_delivery = mark
    runner._persist_reply_with_delivery = persist_with_delivery

    assert asyncio.run(runner.handle_delivery(_delivery("delivery-routine", channel="routine:test"))) is True
    assert marked == [(AGENT, "delivery-routine")]
    assert completed == [("Hello from PDO.", "routine:test", "delivery-routine")]
    assert replies == []
    assert queue.acked == ["delivery-routine"]


def test_provider_chat_runner_preserves_partial_output_without_completion_on_failure(tmp_path: Path) -> None:
    runner, _execution, queue, events, replies, _invocations = _fixture(
        tmp_path,
        execution=_FailureExecution(),
    )
    failures: list[tuple[str, str, str]] = []

    async def fail(_runtime, delivery_id, code, message):
        failures.append((delivery_id, code, message))

    runner._fail_routine_delivery_callback = fail

    assert asyncio.run(runner.handle_delivery(_delivery("delivery-failed", channel="routine:test"))) is True
    assert replies == [("partial output", "routine:test")]
    assert failures == [
        ("delivery-failed", "provider.turn_failed", "the provider turn did not complete successfully")
    ]
    assert events[-1].type == "agent.turn.failed"
    assert queue.acked == ["delivery-failed"]
