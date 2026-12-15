"""Commit only semantically complete Pipecat user turns to PDO."""

from __future__ import annotations

import asyncio

from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    Frame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from app.voice_runtime.agent_bridge import PdoAgentBridge
from app.voice_runtime.contracts import set_voice_span_result, voice_span


class VoiceTurnCommitter(FrameProcessor):
    """Aggregate final STT segments and submit exactly once at a turn boundary."""

    def __init__(self, bridge: PdoAgentBridge) -> None:
        super().__init__()
        self._bridge = bridge
        self._segments: list[str] = []
        self._seen_segments: set[tuple[str, str, str]] = set()
        self._turn_number = 0
        self._commit_task: asyncio.Task[None] | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, UserStartedSpeakingFrame):
            if self._commit_task is not None and not self._commit_task.done():
                await self._bridge.cancel_active_turn("interruption")
            self._segments.clear()
            self._seen_segments.clear()
        elif isinstance(frame, TranscriptionFrame):
            text = frame.text.strip()
            fingerprint = (str(frame.user_id), str(frame.timestamp), text)
            if frame.finalized and text and fingerprint not in self._seen_segments:
                self._seen_segments.add(fingerprint)
                self._segments.append(text)
        elif isinstance(frame, UserStoppedSpeakingFrame):
            transcript = " ".join(self._segments).strip()
            self._segments.clear()
            self._seen_segments.clear()
            if transcript:
                self._turn_number += 1
                self._commit_task = asyncio.create_task(
                    self._commit_turn(
                        transcript,
                        f"turn-{self._turn_number}",
                    ),
                    name=f"pdo-voice-turn-{self._turn_number}",
                )
                self._commit_task.add_done_callback(self._consume_task_result)
        elif isinstance(frame, EndFrame | CancelFrame):
            await self._cancel_commit()

        await self.push_frame(frame, direction)

    async def cleanup(self) -> None:
        await self._cancel_commit()
        await super().cleanup()

    async def _cancel_commit(self) -> None:
        task = self._commit_task
        if task is None or task.done():
            return
        await self._bridge.cancel_active_turn("shutdown")
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _commit_turn(self, transcript: str, turn_id: str) -> None:
        with voice_span(
            "voice.pipeline.turn",
            {
                "voice.capability": "voice",
                "voice.transport": "smallwebrtc",
                "voice.phase": "final_transcript",
                "voice.turn_count": self._turn_number,
            },
        ) as span:
            try:
                await self._bridge.commit_user_turn(transcript, turn_id)
            except asyncio.CancelledError:
                set_voice_span_result(
                    span,
                    result="cancelled",
                    reason_code="voice.pipeline_turn_cancelled",
                )
                raise
            except BaseException:
                set_voice_span_result(
                    span,
                    result="failed",
                    reason_code="voice.pipeline_turn_failed",
                )
                raise
            set_voice_span_result(span, result="committed")

    @staticmethod
    def _consume_task_result(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        task.exception()
