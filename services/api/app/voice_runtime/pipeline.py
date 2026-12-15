"""One live PDO voice pipeline over a caller-owned SmallWebRTC connection."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from time import perf_counter

from pipecat.frames.frames import (
    Frame,
    InterimTranscriptionFrame,
    LLMFullResponseStartFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    UserStartedSpeakingFrame,
)
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.turns.user_stop import (
    SpeechTimeoutUserTurnStopStrategy,
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.turns.user_turn_processor import UserTurnProcessor
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

from app.voice_runtime.agent_bridge import PdoAgentBridge
from app.voice_runtime.turn_committer import VoiceTurnCommitter
from app.voice_runtime.contracts import record_voice_histogram
from app.schemas.organization_voice import VoiceProfileBehaviorV1


PipelineFinished = Callable[[], Awaitable[None]]
PipelineDisconnected = Callable[[], Awaitable[None]]


class _VoiceSttTelemetryProcessor(FrameProcessor):
    def __init__(self) -> None:
        super().__init__()
        self._started_at: float | None = perf_counter()
        self._partial_recorded = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, UserStartedSpeakingFrame):
            self._started_at = perf_counter()
            self._partial_recorded = False
        elif isinstance(frame, InterimTranscriptionFrame) and self._started_at is not None:
            if not self._partial_recorded:
                record_voice_histogram(
                    "pdo.voice.stt.first_partial_ms",
                    (perf_counter() - self._started_at) * 1000,
                    attrs={
                        "voice.capability": "stt",
                        "voice.provider_id": "soniox",
                        "voice.service_id": "soniox.streaming-stt",
                        "voice.result": "partial",
                    },
                )
                self._partial_recorded = True
        elif (
            isinstance(frame, TranscriptionFrame)
            and frame.finalized
            and self._started_at is not None
        ):
            record_voice_histogram(
                "pdo.voice.stt.final_ms",
                (perf_counter() - self._started_at) * 1000,
                attrs={
                    "voice.capability": "stt",
                    "voice.provider_id": "soniox",
                    "voice.service_id": "soniox.streaming-stt",
                    "voice.result": "final",
                },
            )
            self._started_at = None
        await self.push_frame(frame, direction)


class _VoiceTtsTelemetryProcessor(FrameProcessor):
    def __init__(self) -> None:
        super().__init__()
        self._started_at: float | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self._started_at = perf_counter()
        elif isinstance(frame, TTSAudioRawFrame) and self._started_at is not None:
            record_voice_histogram(
                "pdo.voice.tts.first_audio_ms",
                (perf_counter() - self._started_at) * 1000,
                attrs={
                    "voice.capability": "tts",
                    "voice.provider_id": "cartesia",
                    "voice.service_id": "cartesia.websocket-tts",
                    "voice.result": "first_audio",
                },
            )
            self._started_at = None
        await self.push_frame(frame, direction)


def _turn_strategies(behavior: VoiceProfileBehaviorV1) -> UserTurnStrategies:
    if behavior.turn_strategy == "smart_turn_v3":
        stop = TurnAnalyzerUserTurnStopStrategy(
            turn_analyzer=LocalSmartTurnAnalyzerV3(),
            wait_for_transcript=True,
        )
    else:
        stop = SpeechTimeoutUserTurnStopStrategy(
            user_speech_timeout=behavior.turn_stop_secs,
            wait_for_transcript=True,
        )
    return UserTurnStrategies(stop=[stop])


async def run_voice_pipeline(
    *,
    connection: SmallWebRTCConnection,
    stt_service: object,
    tts_service: object,
    bridge: PdoAgentBridge,
    behavior: VoiceProfileBehaviorV1,
    on_disconnected: PipelineDisconnected,
    on_finished: PipelineFinished,
) -> None:
    """Run until disconnect, idle cancellation, or an explicit session stop."""

    transport = SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(
            audio_in_enabled=True,
            audio_in_sample_rate=16000,
            audio_out_enabled=True,
            audio_out_sample_rate=24000,
        ),
    )
    vad = VADProcessor(
        vad_analyzer=SileroVADAnalyzer(
            sample_rate=16000,
            params=VADParams(
                confidence=behavior.vad_threshold,
                start_secs=behavior.vad_start_secs,
                stop_secs=behavior.vad_stop_secs,
                min_volume=0.6,
            ),
        )
    )
    turn_processor = UserTurnProcessor(
        user_turn_strategies=_turn_strategies(behavior),
        user_turn_stop_timeout=float(behavior.max_utterance_secs),
    )
    committer = VoiceTurnCommitter(bridge)
    stt_telemetry = _VoiceSttTelemetryProcessor()
    tts_telemetry = _VoiceTtsTelemetryProcessor()
    pipeline = Pipeline(
        [
            transport.input(),
            stt_service,
            vad,
            stt_telemetry,
            turn_processor,
            committer,
            bridge,
            tts_service,
            tts_telemetry,
            transport.output(),
        ]
    )
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(
            audio_in_sample_rate=16000,
            audio_out_sample_rate=24000,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
        conversation_id=bridge.name,
        enable_rtvi=True,
        idle_timeout_secs=300,
    )
    runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
    await runner.add_workers(worker)

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_transport, _client) -> None:
        await on_disconnected()
        await runner.cancel("client_disconnected")

    try:
        await runner.run()
    finally:
        await bridge.close()
        await on_finished()
