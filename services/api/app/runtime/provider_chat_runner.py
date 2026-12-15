"""Server-owned conversational runner for persisted provider-backed agents."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from app.agent_harnesses import SERVER_OWNED_AGENT_HARNESS_IDS
from app.agent_execution import (
    AgentExecutionContext,
    AgentExecutionError,
    AgentExecutionFacade,
    AgentInvocationRecord,
    AgentRoomEvent,
    AgentTextDeltaEvent,
    AgentTurnCompletedEvent,
    AgentTurnFailedEvent,
    AgentTurnRequest,
    AgentTurnStartedEvent,
    AuthorizedAgentExecution,
    PdoAgentExecutionFacade,
)
from app.pdo_repository import PdoAgentBundle, agent_manifest_sha256, discover_agent_bundles
from app.provider_execution import ProviderExecutionError, ProviderExecutionService, ProviderMessage
from app.provider_resolution import ProviderConnectionResolver, ProviderResolutionError
from app.product_memory import ProductMemory, ProductMemoryError, ProductMemoryScope
from app.runtime.memory_delivery import delivery_memory_source, memory_source_id
from app.schemas.provider_connections import LlmTarget


EmitRoomEvent = Callable[[dict[str, Any], AgentRoomEvent], Awaitable[None]]
PersistReply = Callable[[dict[str, Any], str, str], Awaitable[None]]
PersistReplyWithDelivery = Callable[[dict[str, Any], str, str, str], Awaitable[None]]
MarkDelivery = Callable[[dict[str, Any], str], Awaitable[None]]
FailRoutineDelivery = Callable[[dict[str, Any], str, str, str], Awaitable[None]]
PersistUserTurn = Callable[[dict[str, Any], str, str], Awaitable[None]]
RecordInvocation = Callable[[AgentInvocationRecord], None]
MAX_HISTORY_MESSAGES = 40
MAX_INSTRUCTION_CHARS = 256_000
log = logging.getLogger(__name__)


class _SerializedAgentFacade:
    """Share the room runner's one-turn-at-a-time authority with voice."""

    def __init__(self, lock: asyncio.Lock, facade: AgentExecutionFacade) -> None:
        self._lock = lock
        self._facade = facade

    async def stream_turn(
        self,
        context: AgentExecutionContext,
        agent_public_id: str,
        session_public_id: str,
        turn: AgentTurnRequest,
    ) -> AsyncIterator[AgentRoomEvent]:
        async with self._lock:
            async for event in self._facade.stream_turn(
                context,
                agent_public_id,
                session_public_id,
                turn,
            ):
                yield event

    async def cancel_turn(
        self,
        context: AgentExecutionContext,
        invocation_public_id: str,
        reason: str,
    ) -> None:
        await self._facade.cancel_turn(context, invocation_public_id, reason)


class ProviderChatRunnerError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ProviderChatRunner:
    """Turn durable room deliveries into one facade invocation at a time."""

    def __init__(
        self,
        *,
        runtime: Mapping[str, Any],
        organization_public_id: str,
        project_public_id: str,
        repository_root: str | Path,
        resolver: ProviderConnectionResolver,
        provider_execution: ProviderExecutionService,
        repository_store: Any,
        agent_definition_store: Any,
        message_store: Any,
        queue_store: Any,
        emit_event: EmitRoomEvent,
        persist_reply: PersistReply,
        persist_user_turn: PersistUserTurn,
        persist_reply_with_delivery: PersistReplyWithDelivery | None = None,
        mark_delivery: MarkDelivery | None = None,
        fail_routine_delivery: FailRoutineDelivery | None = None,
        record_invocation: RecordInvocation | None = None,
    ) -> None:
        self._runtime = dict(runtime)
        self._organization_public_id = organization_public_id
        self._project_public_id = project_public_id
        self._repository_root = Path(repository_root).resolve()
        self._resolver = resolver
        self._provider_execution = provider_execution
        self._repository_store = repository_store
        self._agent_definitions = agent_definition_store
        self._messages = message_store
        self._queue = queue_store
        self._emit = emit_event
        self._persist_reply = persist_reply
        self._persist_reply_with_delivery = persist_reply_with_delivery
        self._mark_delivery = mark_delivery
        self._fail_routine_delivery_callback = fail_routine_delivery
        self._persist_user_turn = persist_user_turn
        self._record_invocation = record_invocation or (lambda _record: None)
        self._turn_lock = asyncio.Lock()
        self._active_invocation_id: str | None = None
        self._closed = False
        self._validate_runtime()
        self._captured_bundle = self._load_authorized_bundle()
        self._memory = ProductMemory.from_environment(
            scope=ProductMemoryScope(
                product="pdo",
                organization_id=str(self._runtime["organization_id"]),
                project_id=str(self._runtime["project_id"]),
                agent_id=str(self._runtime["actor_id"]),
                collective_read=True,  # The authorized bundle grants this agent project membership.
            ),
            database=self._captured_bundle.memory_db_path,
        )
        self._recalled_context = ""

    @property
    def runtime_session_id(self) -> str:
        return str(self._runtime["public_id"])

    async def handle_delivery(self, delivery: dict[str, Any]) -> bool:
        if self._closed:
            return False
        async with self._turn_lock:
            if self._closed:
                return False
            payload = delivery.get("payload")
            if not isinstance(payload, Mapping):
                raise ProviderChatRunnerError("provider.delivery_invalid")
            text = str(payload.get("text") or "").strip()
            channel = str(delivery.get("channel") or payload.get("channel") or "general")
            if not text:
                raise ProviderChatRunnerError("provider.delivery_invalid")
            bundle = self._authorized_bundle()
            original = delivery_memory_source(payload, chat_id=str(self._runtime["chat_session_id"]))
            self._recalled_context = ""
            if self._memory is not None:
                contexts = []
                for collective in (False, True):
                    try:
                        contexts.append(await asyncio.to_thread(
                            self._memory.recall, text, collective=collective,
                            chat_id=str(self._runtime["chat_session_id"]), source_id=str(delivery["id"]),
                        ))
                    except ProductMemoryError as exc:
                        log.warning("product_memory_recall_failed actor=%s collective=%s code=%s", self._runtime["actor_id"], collective, exc)
                self._recalled_context = "\n\n".join(context for context in contexts if context)
            facade = self._facade(bundle, channel=channel)
            context = AgentExecutionContext(
                organization_id=str(self._runtime["organization_id"]),
                user_id=str(self._runtime["created_by_user_id"]),
                project_id=str(self._runtime["project_id"]),
                mode="ordinary",
            )
            response: list[str] = []
            terminal = False
            completed = False
            turn_failed = False
            completed_invocation = ""
            if self._mark_delivery is not None and str(delivery.get("channel") or "").startswith("routine:"):
                try:
                    await self._mark_delivery(self._runtime, str(delivery["id"]))
                except Exception:
                    log.exception("routine.delivery.mark_failed delivery_id=%s", delivery["id"])
            try:
                async for event in facade.stream_turn(
                    context,
                    str(self._runtime["actor_id"]),
                    self.runtime_session_id,
                    AgentTurnRequest(
                        text=text,
                        idempotency_key=str(delivery["id"]),
                    ),
                ):
                    if isinstance(event, AgentTurnStartedEvent):
                        self._active_invocation_id = event.invocation_public_id
                    elif isinstance(event, AgentTextDeltaEvent):
                        response.append(event.text)
                    if isinstance(event, AgentTurnFailedEvent):
                        turn_failed = True
                    if isinstance(event, AgentTurnCompletedEvent | AgentTurnFailedEvent):
                        terminal = True
                    if isinstance(event, AgentTurnCompletedEvent) and event.reason == "completed":
                        completed = True
                        completed_invocation = event.invocation_public_id
                    await self._emit(self._runtime, event)
                if response and terminal:
                    if completed and not turn_failed and self._persist_reply_with_delivery is not None:
                        await self._persist_reply_with_delivery(
                            self._runtime,
                            "".join(response),
                            channel,
                            str(delivery["id"]),
                        )
                    else:
                        await self._persist_reply(self._runtime, "".join(response), channel)
                if terminal and (not completed or turn_failed):
                    await self._fail_routine_delivery(
                        str(delivery["id"]),
                        "provider.turn_failed",
                        "the provider turn did not complete successfully",
                    )
                if response and completed and not turn_failed and self._memory is not None and original is not None:
                    try:
                        await asyncio.to_thread(
                            self._memory.capture, user=original["text"], assistant="".join(response),
                            chat_id=str(self._runtime["chat_session_id"]),
                            source_id=memory_source_id(original), run_id=completed_invocation,
                        )
                    except ProductMemoryError as exc:
                        log.warning("product_memory_capture_failed actor=%s code=%s", self._runtime["actor_id"], exc)
                if not terminal:
                    await self._fail_routine_delivery(
                        str(delivery["id"]),
                        "provider.terminal_event_missing",
                        "the provider turn ended without a terminal event",
                    )
                    raise ProviderChatRunnerError("provider.terminal_event_missing")
            except asyncio.CancelledError:
                await self._cancel_active(context, "shutdown")
                raise
            except (AgentExecutionError, ProviderExecutionError, ProviderResolutionError):
                await self._fail_routine_delivery(
                    str(delivery["id"]),
                    "provider.execution_failed",
                    "the provider execution failed",
                )
                await self._emit_failure("agent.provider_execution_failed")
            finally:
                self._active_invocation_id = None
                self._recalled_context = ""
            self._ack(delivery)
            return True

    async def _fail_routine_delivery(self, delivery_id: str, code: str, message: str) -> None:
        if self._fail_routine_delivery_callback is None:
            return
        try:
            await self._fail_routine_delivery_callback(self._runtime, delivery_id, code, message)
        except Exception:
            log.exception("routine.delivery.failure_callback_failed delivery_id=%s", delivery_id)


    async def shutdown(self) -> None:
        self._closed = True
        context = AgentExecutionContext(
            organization_id=str(self._runtime["organization_id"]),
            user_id=str(self._runtime["created_by_user_id"]),
            project_id=str(self._runtime["project_id"]),
            mode="ordinary",
        )
        await self._cancel_active(context, "shutdown")
        async with self._turn_lock:
            return

    def create_voice_facade(self, *, channel: str) -> AgentExecutionFacade:
        """Return the existing agent/session authority with shared turn serialization."""

        return _SerializedAgentFacade(
            self._turn_lock,
            self._facade(self._authorized_bundle(), channel=channel),
        )

    async def persist_voice_user_turn(self, text: str, *, channel: str) -> None:
        await self._persist_user_turn(self._runtime, text, channel)

    async def persist_voice_assistant_turn(self, text: str, *, channel: str) -> None:
        await self._persist_reply(self._runtime, text, channel)

    async def emit_voice_event(self, event: AgentRoomEvent) -> None:
        await self._emit(self._runtime, event)

    def _facade(self, bundle: PdoAgentBundle, *, channel: str) -> PdoAgentExecutionFacade:
        runtime = self._runtime

        def authorize(
            context: AgentExecutionContext,
            agent_public_id: str,
            session_public_id: str,
        ) -> AuthorizedAgentExecution | None:
            if (
                context.organization_id != str(runtime["organization_id"])
                or context.project_id != str(runtime["project_id"])
                or agent_public_id != str(runtime["actor_id"])
                or session_public_id != str(runtime["public_id"])
            ):
                return None
            manifest = bundle.manifest
            try:
                target = LlmTarget(
                    capability="llm",
                    provider_id=str(manifest["provider"]),
                    model_id=str(manifest["model"]),
                    variant_id=(str(manifest.get("variant_id") or "").strip() or None),
                )
            except (KeyError, ValueError):
                return None
            return AuthorizedAgentExecution(
                organization_id=context.organization_id,
                project_id=context.project_id,
                agent_public_id=agent_public_id,
                session_public_id=session_public_id,
                harness_id=str(manifest["harness_id"]),
                target=target,
                connection_public_id=str(manifest["connection_id"]),
            )

        def load_history(_authorized: AuthorizedAgentExecution) -> Sequence[ProviderMessage]:
            history = self._authorized_history(bundle, channel=channel)
            if self._recalled_context:
                return (*history, ProviderMessage("user", self._recalled_context))
            return history

        def record_invocation(record: AgentInvocationRecord) -> None:
            self._active_invocation_id = record.invocation_public_id
            self._record_invocation(record)

        return PdoAgentExecutionFacade(
            resolver=self._resolver,
            provider_execution=self._provider_execution,
            authorize_execution=authorize,
            load_authorized_history=load_history,
            record_invocation=record_invocation,
            authorize_cancellation=lambda context, invocation_id: (
                context.organization_id == str(runtime["organization_id"])
                and context.project_id == str(runtime["project_id"])
                and invocation_id == self._active_invocation_id
            ),
        )

    def _authorized_bundle(self) -> PdoAgentBundle:
        # Revalidate that the repository/index pair is still coherent, but do
        # not replace the binding captured when this runtime started. A
        # manifest update is therefore pending for the next launch instead of
        # hot-switching the active provider/model/adapter mid-session.
        self._load_authorized_bundle()
        return self._captured_bundle

    def _load_authorized_bundle(self) -> PdoAgentBundle:
        attachment = self._repository_store.resolve_attached_repository(
            organization_id=self._runtime["organization_id"],
            project_id=self._runtime["project_id"],
            chat_session_id=self._runtime["chat_session_id"],
        )
        if (
            Path(str(attachment["repository_root"])).resolve() != self._repository_root
            or str(attachment["repository_id"]) != str(self._runtime["repository_id"])
            or str(attachment["repository_attachment_id"])
            != str(self._runtime["repository_attachment_id"])
        ):
            raise ProviderChatRunnerError("provider.runtime_scope_stale")
        bundles = discover_agent_bundles(
            self._repository_root,
            organization_public_id=self._organization_public_id,
            project_public_id=self._project_public_id,
            repair_index=False,
        )
        matches = [
            bundle
            for bundle in bundles
            if bundle.agent_id == str(self._runtime["actor_id"])
            and str(bundle.manifest.get("harness_id") or "")
            == str(self._runtime["harness_profile_id"])
            and str(bundle.manifest.get("harness_id") or "")
            in SERVER_OWNED_AGENT_HARNESS_IDS
        ]
        definition = self._agent_definitions.get_by_public_id(
            organization_id=self._runtime["organization_id"],
            project_id=self._runtime["project_id"],
            public_id=self._runtime["actor_id"],
        )
        if (
            len(matches) != 1
            or definition is None
            or str(definition.get("manifest_sha256") or "") != agent_manifest_sha256(matches[0])
        ):
            raise ProviderChatRunnerError("provider.agent_authority_stale")
        return matches[0]

    def _authorized_history(
        self,
        bundle: PdoAgentBundle,
        *,
        channel: str,
    ) -> tuple[ProviderMessage, ...]:
        try:
            instructions = bundle.instructions_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as error:
            raise ProviderChatRunnerError("provider.agent_instructions_unavailable") from error
        if not instructions or len(instructions) > MAX_INSTRUCTION_CHARS:
            raise ProviderChatRunnerError("provider.agent_instructions_invalid")
        history: list[ProviderMessage] = [ProviderMessage("system", instructions)]
        recent = self._messages.get_recent(
            str(self._runtime["chat_session_id"]),
            count=MAX_HISTORY_MESSAGES + 1,
            channel=channel,
        )
        # The current room message was persisted immediately before its queue
        # delivery.  The facade appends that turn exactly once below.
        for row in recent[:-1]:
            content = str(row.get("text") or "").strip()
            if not content or len(content) > MAX_INSTRUCTION_CHARS:
                continue
            sender = str(row.get("sender") or "")
            role = (
                "system"
                if sender == "system"
                else ("assistant" if sender == str(self._runtime["actor_id"]) else "user")
            )
            history.append(ProviderMessage(role, content))
        return tuple(history)

    async def _cancel_active(
        self,
        context: AgentExecutionContext,
        reason: str,
    ) -> None:
        invocation_id = self._active_invocation_id
        if invocation_id is None:
            return
        try:
            facade = self._facade(self._authorized_bundle(), channel="general")
            await facade.cancel_turn(context, invocation_id, reason)
        except (
            AgentExecutionError,
            ProviderChatRunnerError,
            ProviderExecutionError,
            ProviderResolutionError,
        ):
            return

    async def _emit_failure(self, code: str) -> None:
        event = AgentTurnFailedEvent(
            invocation_public_id=f"pi_failed_{secrets.token_hex(8)}",
            agent_public_id=str(self._runtime["actor_id"]),
            session_public_id=self.runtime_session_id,
            sequence=0,
            code=code,
            retryable=False,
        )
        await self._emit(self._runtime, event)

    def _ack(self, delivery: Mapping[str, Any]) -> None:
        acknowledged = self._queue.ack(
            str(delivery["id"]),
            agent_name=str(self._runtime["actor_id"]),
            organization_id=str(self._runtime["organization_id"]),
            chat_session_id=str(self._runtime["chat_session_id"]),
        )
        if not acknowledged:
            raise ProviderChatRunnerError("provider.delivery_ack_failed")

    def _validate_runtime(self) -> None:
        required = {
            "public_id",
            "organization_id",
            "project_id",
            "repository_id",
            "repository_attachment_id",
            "chat_session_id",
            "actor_id",
            "created_by_user_id",
        }
        if any(not str(self._runtime.get(key) or "").strip() for key in required):
            raise ProviderChatRunnerError("provider.runtime_scope_invalid")
        if self._runtime.get("harness_profile_id") not in SERVER_OWNED_AGENT_HARNESS_IDS:
            raise ProviderChatRunnerError("provider.runtime_harness_invalid")
