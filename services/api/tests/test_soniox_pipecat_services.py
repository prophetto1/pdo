from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from typing import Any

from pipecat.frames.frames import (
    CancelFrame,
    InterimTranscriptionFrame,
    StartFrame,
    TranscriptionFrame,
)
from pydantic import SecretStr
from websockets.protocol import State

from app.voice_runtime.contracts import (
    ResolvedVoiceCredential,
    SonioxSttRuntimeConfig,
)
from app.voice_runtime.service_factory import build_stt_service


SENTINEL_KEY = "pdo-test-soniox-key-never-log-49d61f"
PCM_INPUT = b"\x01\x00\x02\x00"


class FakeWebSocket:
    def __init__(self) -> None:
        self.state = State.OPEN
        self.sent: list[str | bytes] = []
        self.messages: list[str] = []
        self.closed = False

    async def send(self, payload: str | bytes) -> None:
        self.sent.append(payload)

    async def close(self) -> None:
        self.closed = True
        self.state = State.CLOSED

    def __aiter__(self) -> AsyncIterator[str]:
        return self._iterate_messages()

    async def _iterate_messages(self) -> AsyncIterator[str]:
        for message in self.messages:
            yield message


def _credential() -> ResolvedVoiceCredential:
    return ResolvedVoiceCredential(
        provider_id="soniox",
        api_key=SecretStr(SENTINEL_KEY),
    )


def _same_secret(candidate: str) -> bool:
    actual = hashlib.sha256(candidate.encode("utf-8")).digest()
    expected = hashlib.sha256(SENTINEL_KEY.encode("utf-8")).digest()
    return hmac.compare_digest(actual, expected)


def test_soniox_stt_emits_interim_then_final_and_cancels(monkeypatch, capsys) -> None:
    async def scenario() -> list[Any]:
        socket = FakeWebSocket()
        service = build_stt_service("soniox.stt", SonioxSttRuntimeConfig(), _credential())
        pushed: list[Any] = []

        async def connect(_url: str):
            return socket

        async def connect_without_background() -> None:
            await service._connect_websocket()

        async def capture_frame(frame, _direction=None) -> None:
            pushed.append(frame)

        async def noop(*_args, **_kwargs) -> None:
            return None

        monkeypatch.setattr(service, "_websocket_connect", connect)
        monkeypatch.setattr(service, "_connect", connect_without_background)
        monkeypatch.setattr(service, "push_frame", capture_frame)
        monkeypatch.setattr(service, "_handle_transcription", noop)
        monkeypatch.setattr(service, "start_processing_metrics", noop)
        monkeypatch.setattr(service, "stop_processing_metrics", noop)
        monkeypatch.setattr(service, "emit_stt_usage_metrics", noop)

        await service.start(StartFrame(audio_in_sample_rate=16000))
        config = json.loads(str(socket.sent[0]))
        assert config["model"] == "stt-rt-v5"
        assert config["audio_format"] == "pcm_s16le"
        assert config["sample_rate"] == 16000
        assert config["language_hints"] == ["en"]
        assert config["language_hints_strict"] is True
        assert _same_secret(config["api_key"])

        yielded = [frame async for frame in service.run_stt(PCM_INPUT)]
        assert yielded == [None]
        assert socket.sent[-1] == PCM_INPUT

        socket.messages = [
            json.dumps({"tokens": [{"text": "Hel", "is_final": False}]}),
            json.dumps(
                {
                    "tokens": [
                        {"text": "Hello", "is_final": True},
                        {"text": "<end>", "is_final": True},
                    ]
                }
            ),
            json.dumps({"tokens": [], "finished": True}),
        ]
        await service._receive_messages()

        interim = [frame for frame in pushed if isinstance(frame, InterimTranscriptionFrame)]
        final = [frame for frame in pushed if isinstance(frame, TranscriptionFrame)]
        assert [frame.text for frame in interim] == ["Hel"]
        assert [frame.text for frame in final] == ["Hello"]
        assert final[0].finalized is True
        assert pushed.index(interim[0]) < pushed.index(final[0])

        frame_count = len(pushed)
        await service.cancel(CancelFrame())
        assert socket.closed is True
        assert service._websocket is None
        await asyncio.sleep(0)
        assert len(pushed) == frame_count
        return pushed

    asyncio.run(scenario())
    captured = capsys.readouterr()
    assert SENTINEL_KEY not in captured.out
    assert SENTINEL_KEY not in captured.err
