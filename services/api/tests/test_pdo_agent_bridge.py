from __future__ import annotations

import asyncio

from pipecat.frames.frames import (
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from app.voice_runtime.agent_bridge import PdoAgentBridge
from app.voice_runtime.turn_committer import VoiceTurnCommitter
from tests.provider_fakes import voice_provider_handoff_fixture
from app.agent_execution import (
    AgentTextDeltaEvent,
    AgentTurnCompletedEvent,
    AgentTurnStartedEvent,
)


def test_fake_transcript_reaches_pdo_agent_stream_and_synthesized_pcm() -> None:
    async def scenario() -> None:
        handoff = voice_provider_handoff_fixture()
        persisted_user: list[str] = []
        persisted_agent: list[str] = []
        room_events: list[object] = []
        bridge_frames: list[object] = []

        async def persist_user(text: str) -> None:
            persisted_user.append(text)

        async def persist_agent(text: str) -> None:
            persisted_agent.append(text)

        async def emit_event(event: object) -> None:
            room_events.append(event)

        bridge = PdoAgentBridge(
            facade=handoff.agent_facade,
            execution_context=handoff.execution_context,
            voice_session_public_id="vs_fake_loop",
            agent_public_id=handoff.agent_public_id,
            session_public_id=handoff.session_public_id,
            persist_user_turn=persist_user,
            persist_assistant_turn=persist_agent,
            emit_room_event=emit_event,  # type: ignore[arg-type]
        )

        async def capture_bridge_frame(frame: object, _direction=FrameDirection.DOWNSTREAM):
            bridge_frames.append(frame)

        bridge.push_frame = capture_bridge_frame  # type: ignore[method-assign]

        committer = VoiceTurnCommitter(bridge)

        async def discard_committer_frame(_frame: object, _direction=FrameDirection.DOWNSTREAM):
            return None

        committer.push_frame = discard_committer_frame  # type: ignore[method-assign]
        await committer.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await committer.process_frame(
            TranscriptionFrame(
                text="partial text must not commit",
                user_id="browser-user",
                timestamp="2026-08-14T21:59:59Z",
                finalized=False,
            ),
            FrameDirection.DOWNSTREAM,
        )
        await committer.process_frame(
            TranscriptionFrame(
                text="Tell me",
                user_id="browser-user",
                timestamp="2026-08-14T22:00:00Z",
                finalized=True,
            ),
            FrameDirection.DOWNSTREAM,
        )
        await committer.process_frame(
            TranscriptionFrame(
                text="Tell me",
                user_id="browser-user",
                timestamp="2026-08-14T22:00:00Z",
                finalized=True,
            ),
            FrameDirection.DOWNSTREAM,
        )
        await committer.process_frame(
            TranscriptionFrame(
                text="the current state.",
                user_id="browser-user",
                timestamp="2026-08-14T22:00:01Z",
                finalized=True,
            ),
            FrameDirection.DOWNSTREAM,
        )
        await committer.process_frame(UserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        assert committer._commit_task is not None  # noqa: SLF001 - pipeline completion contract
        await asyncio.wait_for(committer._commit_task, timeout=1)  # noqa: SLF001

        assert persisted_user == ["Tell me the current state."]
        assert persisted_agent == ["Hello from PDO."]
        assert [getattr(event, "type") for event in room_events] == [
            "agent.turn.started",
            "agent.message.delta",
            "agent.message.delta",
            "agent.usage",
            "agent.turn.completed",
        ]
        assert isinstance(bridge_frames[0], LLMFullResponseStartFrame)
        assert [frame.text for frame in bridge_frames if isinstance(frame, LLMTextFrame)] == [
            "Hello",
            " from PDO.",
        ]
        assert isinstance(bridge_frames[-1], LLMFullResponseEndFrame)

        # Deterministic fake synthesis proves the streamed text/audio boundary without
        # contacting a provider. Production uses the same LLMTextFrame seam with Cartesia.
        pcm_frames = [
            TTSAudioRawFrame(
                audio=frame.text.encode("utf-8"),
                sample_rate=24_000,
                num_channels=1,
            )
            for frame in bridge_frames
            if isinstance(frame, LLMTextFrame)
        ]
        assert b"".join(frame.audio for frame in pcm_frames) == b"Hello from PDO."
        assert all(frame.sample_rate == 24_000 for frame in pcm_frames)
        assert handoff.invocation_records[0].service_role_id == "voice.response"

        await bridge.commit_user_turn("Tell me the current state.", "turn-1")
        assert persisted_user == ["Tell me the current state."]
        assert len(handoff.invocation_records) == 1
        await bridge.close()

    asyncio.run(scenario())


def test_twenty_final_utterances_preserve_session_affinity_and_commit_once() -> None:
    async def scenario() -> None:
        handoff = voice_provider_handoff_fixture()
        persisted_user: list[str] = []
        persisted_agent: list[str] = []
        room_events: list[object] = []

        async def persist_user(text: str) -> None:
            persisted_user.append(text)

        async def persist_agent(text: str) -> None:
            persisted_agent.append(text)

        async def emit_event(event: object) -> None:
            room_events.append(event)

        bridge = PdoAgentBridge(
            facade=handoff.agent_facade,
            execution_context=handoff.execution_context,
            voice_session_public_id="vs_twenty_turns",
            agent_public_id=handoff.agent_public_id,
            session_public_id=handoff.session_public_id,
            persist_user_turn=persist_user,
            persist_assistant_turn=persist_agent,
            emit_room_event=emit_event,  # type: ignore[arg-type]
        )

        async def discard_frame(_frame: object, _direction=FrameDirection.DOWNSTREAM):
            return None

        bridge.push_frame = discard_frame  # type: ignore[method-assign]
        committer = VoiceTurnCommitter(bridge)
        committer.push_frame = discard_frame  # type: ignore[method-assign]

        expected_user = [f"final utterance {index}" for index in range(1, 21)]
        for index, transcript in enumerate(expected_user, start=1):
            timestamp = f"2026-08-14T22:00:{index:02d}Z"
            await committer.process_frame(
                UserStartedSpeakingFrame(),
                FrameDirection.DOWNSTREAM,
            )
            await committer.process_frame(
                TranscriptionFrame(
                    text=f"partial utterance {index}",
                    user_id="browser-user",
                    timestamp=timestamp,
                    finalized=False,
                ),
                FrameDirection.DOWNSTREAM,
            )
            final_frame = TranscriptionFrame(
                text=transcript,
                user_id="browser-user",
                timestamp=timestamp,
                finalized=True,
            )
            await committer.process_frame(final_frame, FrameDirection.DOWNSTREAM)
            await committer.process_frame(final_frame, FrameDirection.DOWNSTREAM)
            await committer.process_frame(
                UserStoppedSpeakingFrame(),
                FrameDirection.DOWNSTREAM,
            )
            assert committer._commit_task is not None  # noqa: SLF001 - completion contract
            await asyncio.wait_for(committer._commit_task, timeout=1)  # noqa: SLF001

        assert persisted_user == expected_user
        assert persisted_agent == ["Hello from PDO."] * 20
        assert len(handoff.invocation_records) == 20
        assert {record.session_public_id for record in handoff.invocation_records} == {
            handoff.session_public_id
        }
        assert {record.agent_public_id for record in handoff.invocation_records} == {
            handoff.agent_public_id
        }
        assert {record.voice_profile_public_id for record in handoff.invocation_records} == {
            "vp_provider_fixture"
        }
        assert [record.idempotency_key for record in handoff.invocation_records] == [
            f"voice:vs_twenty_turns:turn-{index}" for index in range(1, 21)
        ]
        assert [getattr(event, "type") for event in room_events] == [
            event_type
            for _ in range(20)
            for event_type in (
                "agent.turn.started",
                "agent.message.delta",
                "agent.message.delta",
                "agent.usage",
                "agent.turn.completed",
            )
        ]
        assert committer._turn_number == 20  # noqa: SLF001 - affinity contract

        await committer.cleanup()
        await bridge.close()
        assert not {
            task.get_name()
            for task in asyncio.all_tasks()
            if task is not asyncio.current_task()
            and not task.done()
            and task.get_name().startswith("pdo-voice-")
        }

    asyncio.run(scenario())


def test_interruption_cancels_facade_and_suppresses_late_text_audio() -> None:
    async def scenario() -> None:
        handoff = voice_provider_handoff_fixture()
        started = asyncio.Event()
        cancelled: list[tuple[str, str]] = []
        persisted_assistant: list[str] = []
        room_events: list[object] = []
        frames: list[object] = []

        class LateFacade:
            async def stream_turn(self, _context, agent_id, session_id, _request):  # noqa: ANN001
                yield AgentTurnStartedEvent("pi_late", agent_id, session_id, 1)
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    yield AgentTextDeltaEvent("pi_late", agent_id, session_id, 2, "late")
                    yield AgentTurnCompletedEvent(
                        "pi_late",
                        agent_id,
                        session_id,
                        3,
                        "cancelled",
                    )

            async def cancel_turn(self, _context, invocation: str, reason: str) -> None:  # noqa: ANN001
                cancelled.append((invocation, reason))

        async def persist_assistant(text: str) -> None:
            persisted_assistant.append(text)

        async def emit(event: object) -> None:
            room_events.append(event)

        bridge = PdoAgentBridge(
            facade=LateFacade(),  # type: ignore[arg-type]
            execution_context=handoff.execution_context,
            voice_session_public_id="vs_interrupt",
            agent_public_id=handoff.agent_public_id,
            session_public_id=handoff.session_public_id,
            persist_assistant_turn=persist_assistant,
            emit_room_event=emit,  # type: ignore[arg-type]
        )

        async def capture(frame: object, _direction=FrameDirection.DOWNSTREAM) -> None:
            frames.append(frame)

        bridge.push_frame = capture  # type: ignore[method-assign]
        commit = asyncio.create_task(bridge.commit_user_turn("interrupt me", "turn-1"))
        await asyncio.wait_for(started.wait(), timeout=1)
        await bridge.cancel_active_turn("interruption")
        await asyncio.wait_for(commit, timeout=1)

        assert cancelled == [("pi_late", "interruption")]
        assert [event.type for event in room_events] == [
            "agent.turn.started",
            "agent.turn.completed",
        ]
        assert persisted_assistant == []
        assert not any(isinstance(frame, LLMTextFrame) for frame in frames)
        assert sum(isinstance(frame, InterruptionFrame) for frame in frames) == 1
        assert bridge._active_task is None  # noqa: SLF001 - interruption cleanup contract
        assert bridge._active_invocation_public_id is None  # noqa: SLF001
        assert not {
            task.get_name()
            for task in asyncio.all_tasks()
            if task is not asyncio.current_task()
            and not task.done()
            and task.get_name().startswith("pdo-voice-")
        }
        await bridge.close()

    asyncio.run(scenario())
