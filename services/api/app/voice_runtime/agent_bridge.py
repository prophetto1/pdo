"""Pipecat frame processor backed exclusively by PDO agent execution."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from time import perf_counter

from pipecat.frames.frames import (
    ErrorFrame,
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from app.agent_execution import (
    AgentExecutionContext,
    AgentExecutionFacade,
    AgentRoomEvent,
    AgentTextDeltaEvent,
    AgentTurnCompletedEvent,
    AgentTurnFailedEvent,
    AgentTurnRequest,
    AgentTurnStartedEvent,
)
from app.voice_runtime.contracts import (
    add_voice_counter,
    record_voice_histogram,
    set_voice_span_result,
    voice_span,
)


AsyncTextCallback = Callable[[str], Awaitable[None]]
AsyncEventCallback = Callable[[AgentRoomEvent], Awaitable[None]]


async def _ignore_text(_text: str) -> None:
    return None


async def _ignore_event(_event: AgentRoomEvent) -> None:
    return None


class PdoAgentBridge(FrameProcessor):
    """Convert committed speech turns to the existing PDO room-event stream."""

    def __init__(
        self,
        *,
        facade: AgentExecutionFacade,
        execution_context: AgentExecutionContext,
        voice_session_public_id: str,
        agent_public_id: str,
        session_public_id: str,
        persist_user_turn: AsyncTextCallback = _ignore_text,
        persist_assistant_turn: AsyncTextCallback = _ignore_text,
        emit_room_event: AsyncEventCallback = _ignore_event,
    ) -> None:
        super().__init__()
        if execution_context.mode != "voice":
            raise ValueError("the agent bridge requires a voice execution context")
        self._facade = facade
        self._execution_context = execution_context
        self._voice_session_public_id = voice_session_public_id
        self._agent_public_id = agent_public_id
        self._session_public_id = session_public_id
        self._persist_user_turn = persist_user_turn
        self._persist_assistant_turn = persist_assistant_turn
        self._emit_room_event = emit_room_event
        self._turn_sequence = 0
        self._committed_turn_ids: set[str] = set()
        self._active_invocation_public_id: str | None = None
        self._active_task: asyncio.Task[None] | None = None
        self._suppress_active_output = False
        self._closed = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)

    async def commit_user_turn(self, transcript: str, turn_id: str) -> None:
        if self._closed:
            raise RuntimeError("the agent bridge is closed")
        text = transcript.strip()
        if not text:
            return
        stable_turn_id = turn_id.strip()
        if not stable_turn_id or len(stable_turn_id) > 160:
            raise ValueError("voice turn id is invalid")
        if stable_turn_id in self._committed_turn_ids:
            return
        if self._active_task is not None and not self._active_task.done():
            raise RuntimeError("a voice turn is already active")
        self._committed_turn_ids.add(stable_turn_id)
        try:
            await self._persist_user_turn(text)
        except BaseException:
            self._committed_turn_ids.discard(stable_turn_id)
            raise
        self._turn_sequence += 1
        idempotency_key = f"voice:{self._voice_session_public_id}:{stable_turn_id}"
        self._suppress_active_output = False
        self._active_task = asyncio.create_task(
            self._run_turn(text, idempotency_key),
            name=f"pdo-voice-agent-{turn_id}",
        )
        try:
            await self._active_task
        finally:
            self._active_task = None
            self._active_invocation_public_id = None

    async def _run_turn(self, text: str, idempotency_key: str) -> None:
        with voice_span(
            "voice.agent_bridge.turn",
            {
                "voice.capability": "llm",
                "voice.role_id": "voice.response",
                "voice.transport": "room-stream",
                "voice.turn_count": self._turn_sequence,
            },
        ) as span:
            started = False
            response: list[str] = []
            completed = False
            failed = False
            first_delta_recorded = False
            started_at = perf_counter()
            await self.push_frame(LLMFullResponseStartFrame())
            try:
                async for event in self._facade.stream_turn(
                    self._execution_context,
                    self._agent_public_id,
                    self._session_public_id,
                    AgentTurnRequest(text=text, idempotency_key=idempotency_key),
                ):
                    if isinstance(event, AgentTextDeltaEvent) and self._suppress_active_output:
                        continue
                    await self._emit_room_event(event)
                    if isinstance(event, AgentTurnStartedEvent):
                        started = True
                        self._active_invocation_public_id = event.invocation_public_id
                    elif isinstance(event, AgentTextDeltaEvent):
                        if not started:
                            raise RuntimeError("agent delta arrived before turn start")
                        if not first_delta_recorded:
                            record_voice_histogram(
                                "pdo.voice.agent.ttft_ms",
                                (perf_counter() - started_at) * 1000,
                                attrs={
                                    "voice.capability": "llm",
                                    "voice.role_id": "voice.response",
                                    "voice.result": "first_text",
                                },
                            )
                            first_delta_recorded = True
                        response.append(event.text)
                        await self.push_frame(LLMTextFrame(event.text))
                    elif isinstance(event, AgentTurnFailedEvent):
                        failed = True
                        await self.push_frame(
                            ErrorFrame(error=event.code, fatal=False, processor=self)
                        )
                    elif isinstance(event, AgentTurnCompletedEvent):
                        completed = True
                        break
            except asyncio.CancelledError:
                self._record_turn_terminal(
                    span,
                    result="cancelled",
                    reason_code="voice.agent_turn_cancelled",
                )
                raise
            except BaseException:
                self._record_turn_terminal(
                    span,
                    result="failed",
                    reason_code="voice.agent_turn_failed",
                )
                raise
            finally:
                await self.push_frame(LLMFullResponseEndFrame())
            if completed and response and not self._suppress_active_output:
                await self._persist_assistant_turn("".join(response))
            if completed:
                self._record_turn_terminal(span, result="completed")
            elif failed:
                self._record_turn_terminal(
                    span,
                    result="failed",
                    reason_code="voice.agent_turn_failed",
                )
            else:
                self._record_turn_terminal(
                    span,
                    result="failed",
                    reason_code="voice.agent_protocol_incomplete",
                )

    async def cancel_active_turn(self, reason: str) -> None:
        self._suppress_active_output = True
        invocation = self._active_invocation_public_id
        task = self._active_task
        active = invocation is not None or (task is not None and not task.done())
        if not active:
            return
        started_at = perf_counter()
        failure: BaseException | None = None
        try:
            await self.push_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
        except BaseException as error:
            failure = error
        if invocation is not None:
            try:
                await self._facade.cancel_turn(self._execution_context, invocation, reason)
            except BaseException as error:
                failure = failure or error
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except BaseException as error:
                failure = failure or error
        record_voice_histogram(
            "pdo.voice.interruption.stop_ms",
            (perf_counter() - started_at) * 1000,
            attrs={
                "voice.capability": "voice",
                "voice.result": "failed" if failure is not None else "acknowledged",
                "voice.reason_code": "voice.interrupted",
            },
        )
        if failure is not None:
            raise failure

    @staticmethod
    def _record_turn_terminal(
        span,
        *,
        result: str,
        reason_code: str | None = None,
    ) -> None:
        set_voice_span_result(span, result=result, reason_code=reason_code)
        attrs: dict[str, object] = {
            "voice.capability": "llm",
            "voice.role_id": "voice.response",
            "voice.result": result,
        }
        if reason_code is not None:
            attrs["voice.reason_code"] = reason_code
        add_voice_counter("pdo.voice.turns", attrs=attrs)

    async def close(self) -> None:
        if self._closed:
            return
        await self.cancel_active_turn("shutdown")
        self._closed = True
        await self.cleanup()
