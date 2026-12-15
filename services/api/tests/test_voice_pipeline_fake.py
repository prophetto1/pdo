from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.schemas.organization_voice import VoiceProfileBehaviorV1


def test_pipeline_wires_small_webrtc_smart_turn_bridge_and_cartesia(monkeypatch) -> None:
    from app.voice_runtime import pipeline as module

    records: dict[str, object] = {}
    input_processor = object()
    output_processor = object()
    stt_service = object()
    tts_service = object()
    connection = object()

    class FakeTransport:
        def __init__(self, *, webrtc_connection, params) -> None:
            assert webrtc_connection is connection
            records["transport_params"] = params
            records["transport"] = self
            self.handlers: dict[str, object] = {}

        def input(self):
            return input_processor

        def output(self):
            return output_processor

        def event_handler(self, name: str):
            def register(callback):
                self.handlers[name] = callback
                return callback

            return register

    class FakeBridge:
        name = "pdo-voice-fake"

        def __init__(self) -> None:
            self.closed = 0

        async def close(self) -> None:
            self.closed += 1

    class FakeRunner:
        def __init__(self, *, handle_sigint: bool, handle_sigterm: bool) -> None:
            assert handle_sigint is False
            assert handle_sigterm is False
            records["runner"] = self
            self.cancel_reasons: list[str] = []

        async def add_workers(self, worker) -> None:
            records["added_worker"] = worker

        async def cancel(self, reason: str) -> None:
            self.cancel_reasons.append(reason)

        async def run(self) -> None:
            transport = records["transport"]
            callback = transport.handlers["on_client_disconnected"]
            await callback(transport, object())

    def fake_transport_params(**values):
        return SimpleNamespace(**values)

    def fake_vad_params(**values):
        records["vad_params"] = values
        return values

    def fake_vad_analyzer(*, sample_rate: int, params):
        records["vad_analyzer"] = {"sample_rate": sample_rate, "params": params}
        return "silero-vad"

    def fake_vad_processor(*, vad_analyzer):
        assert vad_analyzer == "silero-vad"
        return "vad-processor"

    def fake_smart_turn():
        records["smart_turn_model"] = "local-smart-turn-v3"
        return "local-smart-turn-v3"

    def fake_turn_analyzer_strategy(*, turn_analyzer, wait_for_transcript: bool):
        records["turn_analyzer_strategy"] = {
            "turn_analyzer": turn_analyzer,
            "wait_for_transcript": wait_for_transcript,
        }
        return "smart-turn-stop"

    def fake_speech_timeout_strategy(*, user_speech_timeout: float, wait_for_transcript: bool):
        records["speech_timeout_strategy"] = {
            "user_speech_timeout": user_speech_timeout,
            "wait_for_transcript": wait_for_transcript,
        }
        return "vad-only-stop"

    def fake_turn_strategies(*, stop):
        records["turn_strategies"] = stop
        return {"stop": stop}

    def fake_turn_processor(*, user_turn_strategies, user_turn_stop_timeout: float):
        records["processor_strategies"] = user_turn_strategies
        records["turn_timeout"] = user_turn_stop_timeout
        return "smart-turn-processor"

    def fake_committer(bridge):
        records["committer_bridge"] = bridge
        return "turn-committer"

    def fake_stt_telemetry():
        return "stt-telemetry"

    def fake_tts_telemetry():
        return "tts-telemetry"

    def fake_pipeline(processors):
        records["processors"] = processors
        return "pipeline"

    def fake_pipeline_params(**values):
        records["pipeline_params"] = values
        return values

    def fake_worker(pipeline, **values):
        assert pipeline == "pipeline"
        records["worker_values"] = values
        return "pipeline-worker"

    monkeypatch.setattr(module, "SmallWebRTCTransport", FakeTransport)
    monkeypatch.setattr(module, "TransportParams", fake_transport_params)
    monkeypatch.setattr(module, "VADParams", fake_vad_params)
    monkeypatch.setattr(module, "SileroVADAnalyzer", fake_vad_analyzer)
    monkeypatch.setattr(module, "VADProcessor", fake_vad_processor)
    monkeypatch.setattr(module, "LocalSmartTurnAnalyzerV3", fake_smart_turn)
    monkeypatch.setattr(module, "TurnAnalyzerUserTurnStopStrategy", fake_turn_analyzer_strategy)
    monkeypatch.setattr(module, "SpeechTimeoutUserTurnStopStrategy", fake_speech_timeout_strategy)
    monkeypatch.setattr(module, "UserTurnStrategies", fake_turn_strategies)
    monkeypatch.setattr(module, "UserTurnProcessor", fake_turn_processor)
    monkeypatch.setattr(module, "VoiceTurnCommitter", fake_committer)
    monkeypatch.setattr(module, "_VoiceSttTelemetryProcessor", fake_stt_telemetry)
    monkeypatch.setattr(module, "_VoiceTtsTelemetryProcessor", fake_tts_telemetry)
    monkeypatch.setattr(module, "Pipeline", fake_pipeline)
    monkeypatch.setattr(module, "PipelineParams", fake_pipeline_params)
    monkeypatch.setattr(module, "PipelineWorker", fake_worker)
    monkeypatch.setattr(module, "WorkerRunner", FakeRunner)

    async def scenario() -> None:
        bridge = FakeBridge()
        finished = 0

        async def on_finished() -> None:
            nonlocal finished
            finished += 1

        disconnected = 0

        async def on_disconnected() -> None:
            nonlocal disconnected
            disconnected += 1

        await module.run_voice_pipeline(
            connection=connection,  # type: ignore[arg-type]
            stt_service=stt_service,
            tts_service=tts_service,
            bridge=bridge,  # type: ignore[arg-type]
            behavior=VoiceProfileBehaviorV1(),
            on_disconnected=on_disconnected,
            on_finished=on_finished,
        )

        assert records["processors"] == [
            input_processor,
            stt_service,
            "vad-processor",
            "stt-telemetry",
            "smart-turn-processor",
            "turn-committer",
            bridge,
            tts_service,
            "tts-telemetry",
            output_processor,
        ]
        assert vars(records["transport_params"]) == {
            "audio_in_enabled": True,
            "audio_in_sample_rate": 16_000,
            "audio_out_enabled": True,
            "audio_out_sample_rate": 24_000,
        }
        assert records["vad_analyzer"] == {
            "sample_rate": 16_000,
            "params": {
                "confidence": 0.7,
                "start_secs": 0.2,
                "stop_secs": 0.8,
                "min_volume": 0.6,
            },
        }
        assert records["smart_turn_model"] == "local-smart-turn-v3"
        assert records["turn_analyzer_strategy"] == {
            "turn_analyzer": "local-smart-turn-v3",
            "wait_for_transcript": True,
        }
        assert records["turn_strategies"] == ["smart-turn-stop"]
        assert records["processor_strategies"] == {"stop": ["smart-turn-stop"]}
        assert records["turn_timeout"] == 60.0
        assert records["pipeline_params"] == {
            "audio_in_sample_rate": 16_000,
            "audio_out_sample_rate": 24_000,
            "enable_metrics": True,
            "enable_usage_metrics": True,
        }
        assert records["worker_values"] == {
            "params": records["pipeline_params"],
            "conversation_id": bridge.name,
            "enable_rtvi": True,
            "idle_timeout_secs": 300,
        }
        assert records["added_worker"] == "pipeline-worker"
        assert records["runner"].cancel_reasons == ["client_disconnected"]
        assert bridge.closed == 1
        assert disconnected == 1
        assert finished == 1

        vad_only = module._turn_strategies(  # noqa: SLF001 - strategy-selection contract
            VoiceProfileBehaviorV1(turn_strategy="vad_only", turn_stop_secs=2.5)
        )
        assert vad_only == {"stop": ["vad-only-stop"]}
        assert records["speech_timeout_strategy"] == {
            "user_speech_timeout": 2.5,
            "wait_for_transcript": True,
        }

    asyncio.run(scenario())
