from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path

import pytest

from app.provider_catalog import (
    CatalogQuery,
    CatalogTargetDescriptor,
    ProviderCatalogService,
    select_catalog_adapter,
)
from app.provider_connections import (
    InMemoryProviderConnectionStore,
    ProviderConnection,
    ProviderConnectionService,
)
from app.provider_credentials import CredentialCrypto, CredentialKeyring
from app.schemas.provider_connections import (
    ProviderConnectionCreate,
    ProviderCredentialReplace,
)
from app.voice_verification import (
    AttendedSpeechFixture,
    PipecatSpeechTargetProbe,
    VoiceProbeResult,
    VoiceVerificationProducer,
    load_attended_speech_fixture,
)


ORG = "11111111-1111-1111-1111-111111111111"
ACTOR = "22222222-2222-2222-2222-222222222222"
SENTINEL = "pdo-test-speech-secret-never-return"


@pytest.fixture(scope="module")
def catalog() -> ProviderCatalogService:
    return ProviderCatalogService.from_repository()


def _crypto() -> CredentialCrypto:
    return CredentialCrypto(
        CredentialKeyring.parse(
            '{"test":"MDAxMTIyMzM0NDU1NjY3Nzg4ODk5YWFiYmNjZGVlZmY"}',
            "test",
        )
    )


def _descriptor(
    catalog: ProviderCatalogService,
    *,
    capability: str,
    provider_id: str,
) -> CatalogTargetDescriptor:
    page = catalog.list_targets(
        CatalogQuery(capability=capability, provider_id=provider_id, limit=100)  # type: ignore[arg-type]
    )
    assert page.items
    return page.items[0]


def _configured_probe(
    catalog: ProviderCatalogService,
    descriptor: CatalogTargetDescriptor,
    *,
    attended_fixture: AttendedSpeechFixture | None = None,
) -> tuple[PipecatSpeechTargetProbe, ProviderConnection]:
    crypto = _crypto()
    store = InMemoryProviderConnectionStore()
    service = ProviderConnectionService(
        store,
        lookup_provider=catalog.connection_facts,
        crypto=crypto,
    )
    target = descriptor.target
    facts = catalog.connection_facts(target.provider_id)
    assert facts is not None
    auth = next(
        item
        for item in facts.auth_methods.values()
        if item.credential_schema is not None and "api" in item.connection_kinds
    )
    assert auth.credential_schema is not None
    connection = service.create(
        organization_id=ORG,
        actor_user_id=ACTOR,
        actor_role="owner",
        request=ProviderConnectionCreate(
            label=f"{target.provider_id} verification fixture",
            provider_id=target.provider_id,
            connection_kind="api",
            auth_method_id=auth.auth_method_id,
            capabilities=[target.capability],
            enabled=True,
        ),
    )
    connection = service.replace_credential(
        organization_id=ORG,
        actor_user_id=ACTOR,
        actor_role="owner",
        public_id=connection.public_id,
        request=ProviderCredentialReplace(
            credential_schema_id=auth.credential_schema.schema_id,
            credential_schema_version=auth.credential_schema.version,
            fields={"api_key": SENTINEL},
            expected_version=connection.version,
        ),
    )
    return (
        PipecatSpeechTargetProbe(
            crypto=crypto,
            connections=store,
            catalog=catalog,
            attended_fixture=attended_fixture,
            timeout_seconds=0.5,
        ),
        connection,
    )


def _selected_adapter(
    descriptor: CatalogTargetDescriptor,
    connection: ProviderConnection,
):
    return select_catalog_adapter(
        descriptor,
        connection_kind=connection.connection_kind,
        auth_method_id=connection.auth_method_id,
        endpoint_profile_id=connection.endpoint_profile_id,
        runtime_profile_id=connection.runtime_profile_id,
    )


def test_configured_soniox_runtime_check_uses_scoped_secret_and_returns_only_metrics(
    catalog: ProviderCatalogService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    descriptor = _descriptor(catalog, capability="stt", provider_id="soniox")
    probe, connection = _configured_probe(catalog, descriptor)
    sentinel_digest = hashlib.sha256(SENTINEL.encode("utf-8")).digest()

    async def fake_soniox(api_key: str, cancellation: asyncio.Event) -> VoiceProbeResult:
        assert not cancellation.is_set()
        assert hashlib.sha256(api_key.encode("utf-8")).digest() == sentinel_digest
        return VoiceProbeResult(
            True,
            {"end_to_end_latency_ms": 3.5, "stream_chunk_count": 1},
            None,
        )

    monkeypatch.setattr(probe, "_probe_soniox_runtime", fake_soniox)

    result = asyncio.run(
        probe.verify(
            connection=connection,
            descriptor=descriptor,
            adapter=_selected_adapter(descriptor, connection),
            verification_kind="runtime",
            cancellation=asyncio.Event(),
        )
    )

    assert result.passed is True
    assert result.safe_error_code is None
    assert result.metrics == {"end_to_end_latency_ms": 3.5, "stream_chunk_count": 1}
    assert SENTINEL not in repr(result)


def test_configured_cartesia_runtime_check_dispatches_exact_voice_without_returning_audio(
    catalog: ProviderCatalogService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    descriptor = _descriptor(catalog, capability="tts", provider_id="cartesia")
    probe, connection = _configured_probe(catalog, descriptor)
    called: list[str] = []

    async def fake_cartesia(
        api_key: str,
        voice_id: str,
        cancellation: asyncio.Event,
    ) -> VoiceProbeResult:
        assert api_key == SENTINEL
        assert not cancellation.is_set()
        called.append(voice_id)
        return VoiceProbeResult(
            True,
            {
                "first_token_latency_ms": 4.0,
                "end_to_end_latency_ms": 6.0,
                "stream_chunk_count": 1,
            },
            None,
        )

    monkeypatch.setattr(probe, "_probe_cartesia_runtime", fake_cartesia)

    result = asyncio.run(
        probe.verify(
            connection=connection,
            descriptor=descriptor,
            adapter=_selected_adapter(descriptor, connection),
            verification_kind="runtime",
            cancellation=asyncio.Event(),
        )
    )

    assert result.passed is True
    assert called == [descriptor.target.voice_id]  # type: ignore[union-attr]
    assert set(result.metrics) == {
        "first_token_latency_ms",
        "end_to_end_latency_ms",
        "stream_chunk_count",
    }
    assert SENTINEL not in repr(result)


def test_attended_fixture_loader_is_complete_absolute_hash_bound_and_content_safe(
    tmp_path: Path,
) -> None:
    pcm = b"\x00\x00" * 1_600
    fixture_path = tmp_path / "known-phrase.pcm"
    fixture_path.write_bytes(pcm)
    pcm_digest = hashlib.sha256(pcm).hexdigest()
    transcript_digest = hashlib.sha256(b"known phrase").hexdigest()

    fixture = load_attended_speech_fixture(
        path=str(fixture_path.resolve()),
        pcm_sha256=pcm_digest,
        expected_transcript_sha256=transcript_digest,
    )

    assert fixture is not None
    assert fixture.pcm_s16le == pcm
    assert fixture.expected_transcript_sha256 == transcript_digest
    assert pcm.hex() not in repr(fixture)
    assert load_attended_speech_fixture(
        path="",
        pcm_sha256="",
        expected_transcript_sha256="",
    ) is None

    with pytest.raises(ValueError, match="configuration is incomplete"):
        load_attended_speech_fixture(
            path=str(fixture_path.resolve()),
            pcm_sha256=pcm_digest,
            expected_transcript_sha256="",
        )
    with pytest.raises(ValueError, match="hash does not match"):
        load_attended_speech_fixture(
            path=str(fixture_path.resolve()),
            pcm_sha256="0" * 64,
            expected_transcript_sha256=transcript_digest,
        )
    with pytest.raises(ValueError, match="absolute PCM file"):
        load_attended_speech_fixture(
            path="relative.pcm",
            pcm_sha256=pcm_digest,
            expected_transcript_sha256=transcript_digest,
        )


def test_voice_check_stays_fail_closed_without_hash_bound_attended_fixture(
    catalog: ProviderCatalogService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    descriptor = _descriptor(catalog, capability="stt", provider_id="soniox")
    probe, connection = _configured_probe(catalog, descriptor)

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("a voice-readiness request must not masquerade as a protocol probe")

    monkeypatch.setattr(probe, "_probe_soniox_runtime", forbidden)
    result = asyncio.run(
        probe.verify(
            connection=connection,
            descriptor=descriptor,
            adapter=_selected_adapter(descriptor, connection),
            verification_kind="voice",
            cancellation=asyncio.Event(),
        )
    )

    assert result == VoiceProbeResult(
        False,
        {},
        "voice.attended_fixture_unavailable",
    )


@pytest.mark.parametrize("cleanup_fails", (False, True))
def test_soniox_attended_probe_matches_only_normalized_digest_and_cleans_up(
    catalog: ProviderCatalogService,
    monkeypatch: pytest.MonkeyPatch,
    cleanup_fails: bool,
) -> None:
    from app.voice_runtime import service_factory

    descriptor = _descriptor(catalog, capability="stt", provider_id="soniox")
    fixture = AttendedSpeechFixture(
        pcm_s16le=b"\x01\x00" * 3_200,
        pcm_sha256=hashlib.sha256(b"\x01\x00" * 3_200).hexdigest(),
        expected_transcript_sha256=hashlib.sha256(b"hello world").hexdigest(),
    )
    probe, _connection = _configured_probe(
        catalog,
        descriptor,
        attended_fixture=fixture,
    )

    class FakeSocket:
        def __init__(self) -> None:
            self.sent: list[str | bytes] = []
            self.responses = iter(
                (
                    json.dumps(
                        {
                            "tokens": [
                                {"text": "Hello ", "is_final": True},
                                {"text": "WORLD", "is_final": True},
                                {"text": "<end>", "is_final": True},
                            ]
                        }
                    ),
                )
            )

        async def send(self, payload: str | bytes) -> None:
            self.sent.append(payload)

        async def recv(self) -> str:
            return next(self.responses)

    class FakeService:
        def __init__(self) -> None:
            self._websocket = FakeSocket()
            self._api_key = SENTINEL
            self.cleanup_calls = 0

        async def _connect_websocket(self) -> None:
            return None

        async def cleanup(self) -> None:
            self.cleanup_calls += 1
            if cleanup_fails:
                raise RuntimeError("fixture cleanup failure")

    service = FakeService()
    monkeypatch.setattr(service_factory, "build_stt_service", lambda *_args: service)

    result = asyncio.run(
        probe._probe_soniox_voice(SENTINEL, asyncio.Event(), fixture)
    )

    if cleanup_fails:
        assert result == VoiceProbeResult(False, {}, "voice.runtime_cleanup_failed")
    else:
        assert result.passed is True
        assert result.safe_error_code is None
        assert result.metrics["known_phrase_match"] is True
        assert result.metrics["cleanup_ok"] is True
        assert set(result.metrics) == {
            "first_token_latency_ms",
            "end_to_end_latency_ms",
            "stream_chunk_count",
            "known_phrase_match",
            "cleanup_ok",
        }
    assert service.cleanup_calls == 1
    assert service._api_key == ""
    assert service._websocket.sent == [
        fixture.pcm_s16le[:3_200],
        fixture.pcm_s16le[3_200:],
        '{"type":"finalize"}',
    ]
    assert SENTINEL not in repr(result)
    assert "Hello" not in repr(result)


@pytest.mark.parametrize("cleanup_fails", (False, True))
def test_cartesia_attended_probe_proves_playable_cancelled_audio_without_retention(
    catalog: ProviderCatalogService,
    monkeypatch: pytest.MonkeyPatch,
    cleanup_fails: bool,
) -> None:
    from app.voice_runtime import service_factory

    descriptor = _descriptor(catalog, capability="tts", provider_id="cartesia")
    probe, _connection = _configured_probe(catalog, descriptor)
    audio = b"\x00\x00" * 320

    class FakeSocket:
        def __init__(self) -> None:
            self.sent: list[str] = []
            self.context_id = ""
            self.responses = 0

        async def send(self, payload: str) -> None:
            self.sent.append(payload)

        async def recv(self) -> str:
            self.responses += 1
            if self.responses == 1:
                return json.dumps(
                    {
                        "context_id": self.context_id,
                        "type": "chunk",
                        "data": base64.b64encode(audio).decode("ascii"),
                    }
                )
            return json.dumps({"context_id": self.context_id, "type": "done"})

    class FakeService:
        def __init__(self) -> None:
            self._websocket = FakeSocket()
            self._api_key = SENTINEL
            self._output_sample_rate = 0
            self.cleanup_calls = 0

        async def _connect_websocket(self) -> None:
            return None

        def _build_msg(
            self,
            *,
            text: str,
            continue_transcript: bool,
            context_id: str,
        ) -> str:
            assert "playable streaming audio" in text
            assert continue_transcript is False
            assert self._output_sample_rate == 24_000
            self._websocket.context_id = context_id
            return json.dumps({"context_id": context_id, "sample_rate": 24_000})

        async def cleanup(self) -> None:
            self.cleanup_calls += 1
            if cleanup_fails:
                raise RuntimeError("fixture cleanup failure")

    service = FakeService()
    monkeypatch.setattr(service_factory, "build_tts_service", lambda *_args: service)

    result = asyncio.run(
        probe._probe_cartesia_voice(
            SENTINEL,
            descriptor.target.voice_id,  # type: ignore[union-attr]
            asyncio.Event(),
        )
    )

    if cleanup_fails:
        assert result == VoiceProbeResult(False, {}, "voice.runtime_cleanup_failed")
    else:
        assert result.passed is True
        assert result.safe_error_code is None
        assert result.metrics["playable_audio_ok"] is True
        assert result.metrics["interruption_ok"] is True
        assert result.metrics["cleanup_ok"] is True
        assert set(result.metrics) == {
            "first_token_latency_ms",
            "end_to_end_latency_ms",
            "cancellation_latency_ms",
            "stream_chunk_count",
            "playable_audio_ok",
            "interruption_ok",
            "cleanup_ok",
        }
    assert service.cleanup_calls == 1
    assert service._api_key == ""
    assert len(service._websocket.sent) == 2
    assert json.loads(service._websocket.sent[1]) == {
        "context_id": service._websocket.context_id,
        "cancel": True,
    }
    assert base64.b64encode(audio).decode("ascii") not in repr(result)
    assert SENTINEL not in repr(result)


def test_cleanup_failure_writes_no_readiness_evidence() -> None:
    class FakeContext:
        cataloged = True
        packaged = True
        connected = True
        target_enabled = True

    class FakeVerificationService:
        def __init__(self) -> None:
            self.current_readiness = object()
            self.current_calls = 0

        def record(self, _result):
            raise AssertionError("cleanup failure must not append readiness evidence")

        def current(self, context):
            assert context is readiness_context
            self.current_calls += 1
            return self.current_readiness

    readiness_context = FakeContext()
    verification_service = FakeVerificationService()
    producer = VoiceVerificationProducer(verification_service)  # type: ignore[arg-type]

    async def cleanup_failed_probe() -> VoiceProbeResult:
        return VoiceProbeResult(False, {}, "voice.runtime_cleanup_failed")

    readiness = asyncio.run(
        producer.verify(
            context=readiness_context,  # type: ignore[arg-type]
            actor_user_id=ACTOR,
            probe=cleanup_failed_probe,
        )
    )

    assert readiness is verification_service.current_readiness
    assert verification_service.current_calls == 1


def test_soniox_cleanup_failure_replaces_a_successful_protocol_result(
    catalog: ProviderCatalogService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.voice_runtime import service_factory

    descriptor = _descriptor(catalog, capability="stt", provider_id="soniox")
    probe, _connection = _configured_probe(catalog, descriptor)

    class FakeSocket:
        def __init__(self) -> None:
            self.sent: list[str | bytes] = []

        async def send(self, payload: str | bytes) -> None:
            self.sent.append(payload)

        async def recv(self) -> str:
            return json.dumps({"tokens": [], "finished": True})

    class FakeService:
        def __init__(self) -> None:
            self._websocket = FakeSocket()
            self._api_key = SENTINEL

        async def _connect_websocket(self) -> None:
            return None

        async def cleanup(self) -> None:
            raise RuntimeError("fixture cleanup failure")

    service = FakeService()
    monkeypatch.setattr(service_factory, "build_stt_service", lambda *_args: service)

    result = asyncio.run(probe._probe_soniox_runtime(SENTINEL, asyncio.Event()))

    assert result == VoiceProbeResult(False, {}, "voice.runtime_cleanup_failed")
    assert service._api_key == ""
    assert service._websocket.sent[-2:] == [b"\x00\x00" * 1600, '{"type":"finalize"}']


def test_cartesia_cleanup_failure_replaces_a_successful_protocol_result(
    catalog: ProviderCatalogService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.voice_runtime import service_factory

    descriptor = _descriptor(catalog, capability="tts", provider_id="cartesia")
    probe, _connection = _configured_probe(catalog, descriptor)

    class FakeSocket:
        def __init__(self) -> None:
            self.sent: list[str] = []
            self.context_id = ""
            self.response_count = 0

        async def send(self, payload: str) -> None:
            self.sent.append(payload)

        async def recv(self) -> str:
            self.response_count += 1
            if self.response_count == 1:
                return json.dumps(
                    {
                        "context_id": self.context_id,
                        "type": "chunk",
                        "data": "AAA=",
                    }
                )
            return json.dumps({"context_id": self.context_id, "type": "done"})

    class FakeService:
        def __init__(self) -> None:
            self._websocket = FakeSocket()
            self._api_key = SENTINEL
            self.cleanup_calls = 0

        async def _connect_websocket(self) -> None:
            return None

        def _build_msg(
            self,
            *,
            text: str,
            continue_transcript: bool,
            context_id: str,
        ) -> str:
            assert text == "OK."
            assert continue_transcript is False
            self._websocket.context_id = context_id
            return json.dumps({"context_id": context_id})

        async def cleanup(self) -> None:
            self.cleanup_calls += 1
            raise RuntimeError("fixture cleanup failure")

    service = FakeService()
    monkeypatch.setattr(service_factory, "build_tts_service", lambda *_args: service)

    result = asyncio.run(
        probe._probe_cartesia_runtime(
            SENTINEL,
            descriptor.target.voice_id,  # type: ignore[union-attr]
            asyncio.Event(),
        )
    )

    assert result == VoiceProbeResult(False, {}, "voice.runtime_cleanup_failed")
    assert service.cleanup_calls == 1
    assert service._api_key == ""
    assert len(service._websocket.sent) == 1


@pytest.mark.parametrize(
    ("capability", "provider_id"),
    (("stt", "soniox"), ("tts", "cartesia")),
)
def test_cleanup_failure_does_not_replace_cancellation(
    catalog: ProviderCatalogService,
    monkeypatch: pytest.MonkeyPatch,
    capability: str,
    provider_id: str,
) -> None:
    from app.voice_runtime import service_factory

    descriptor = _descriptor(catalog, capability=capability, provider_id=provider_id)
    probe, _connection = _configured_probe(catalog, descriptor)

    class FakeService:
        def __init__(self) -> None:
            self._websocket = None
            self._api_key = SENTINEL
            self.cleanup_calls = 0

        async def _connect_websocket(self) -> None:
            await asyncio.sleep(10)

        async def cleanup(self) -> None:
            self.cleanup_calls += 1
            raise RuntimeError("fixture cleanup failure")

    service = FakeService()
    if capability == "stt":
        monkeypatch.setattr(service_factory, "build_stt_service", lambda *_args: service)
    else:
        monkeypatch.setattr(service_factory, "build_tts_service", lambda *_args: service)
    cancellation = asyncio.Event()
    cancellation.set()

    if capability == "stt":
        result = asyncio.run(probe._probe_soniox_runtime(SENTINEL, cancellation))
    else:
        result = asyncio.run(
            probe._probe_cartesia_runtime(
                SENTINEL,
                descriptor.target.voice_id,  # type: ignore[union-attr]
                cancellation,
            )
        )

    assert result == VoiceProbeResult(False, {}, "provider.action_cancelled")
    assert service.cleanup_calls == 1
    assert service._api_key == ""
