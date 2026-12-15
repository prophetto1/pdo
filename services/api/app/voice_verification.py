"""Trusted speech-target verification producer for the provider control plane."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field as dataclass_field
from hashlib import sha256
import json
from pathlib import Path
import re
import time
import uuid
from typing import Literal

from pydantic import SecretStr

from app.provider_catalog import CatalogTargetDescriptor, ProviderCatalogService
from app.provider_connections import ProviderConnection, ProviderConnectionStore
from app.provider_credentials import (
    CredentialBinding,
    CredentialConsumerError,
    CredentialCrypto,
    CredentialRecord,
    ProviderCredentialBroker,
)
from app.provider_verification import (
    ProviderReadiness,
    ProviderVerificationService,
    ReadinessContext,
    TrustedVerificationResult,
)
from app.schemas.provider_catalog import SttAdapterDescriptor, TtsAdapterDescriptor
from app.schemas.provider_connections import SttTarget, TtsTarget


@dataclass(frozen=True, slots=True)
class VoiceProbeResult:
    passed: bool
    metrics: Mapping[str, int | float | bool]
    safe_error_code: str | None


VoiceProbe = Callable[[], Awaitable[VoiceProbeResult]]


@dataclass(frozen=True, slots=True)
class AttendedSpeechFixture:
    pcm_s16le: bytes = dataclass_field(repr=False)
    pcm_sha256: str
    expected_transcript_sha256: str

    def __post_init__(self) -> None:
        if not 3_200 <= len(self.pcm_s16le) <= 10_000_000 or len(self.pcm_s16le) % 2:
            raise ValueError("attended speech PCM is invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", self.pcm_sha256):
            raise ValueError("attended speech PCM hash is invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", self.expected_transcript_sha256):
            raise ValueError("attended transcript hash is invalid")
        if sha256(self.pcm_s16le).hexdigest() != self.pcm_sha256:
            raise ValueError("attended speech PCM hash does not match")


def load_attended_speech_fixture(
    *,
    path: str,
    pcm_sha256: str,
    expected_transcript_sha256: str,
) -> AttendedSpeechFixture | None:
    values = tuple(value.strip() for value in (path, pcm_sha256, expected_transcript_sha256))
    if not any(values):
        return None
    if not all(values):
        raise ValueError("attended speech fixture configuration is incomplete")
    fixture_path = Path(values[0])
    if not fixture_path.is_absolute() or fixture_path.suffix.casefold() != ".pcm":
        raise ValueError("attended speech fixture path must be an absolute PCM file")
    try:
        body = fixture_path.read_bytes()
    except OSError as error:
        raise ValueError("attended speech fixture is unavailable") from error
    return AttendedSpeechFixture(
        pcm_s16le=body,
        pcm_sha256=values[1],
        expected_transcript_sha256=values[2],
    )


class VoiceVerificationProducer:
    """Run one attended/internal probe and append bounded exact-target evidence."""

    VERIFIER_VERSION = "pdo-voice-target-verifier-v1"

    def __init__(self, verification_service: ProviderVerificationService) -> None:
        self._verification_service = verification_service

    async def verify(
        self,
        *,
        context: ReadinessContext,
        actor_user_id: str,
        probe: VoiceProbe,
    ) -> ProviderReadiness:
        result = await probe()
        if not result.passed and result.safe_error_code == "voice.runtime_cleanup_failed":
            return self._verification_service.current(context)
        prerequisites = {
            "cataloged": context.cataloged,
            "packaged": context.packaged,
            "connected": context.connected,
            "target_enabled": context.target_enabled,
        }
        passed = result.passed and all(prerequisites.values())
        safe_error_code = result.safe_error_code
        if not passed and safe_error_code is None:
            safe_error_code = "voice.prerequisite_failed"
        if passed:
            safe_error_code = None
        return self._verification_service.record(
            TrustedVerificationResult.create(
                context=context,
                verification_kind="voice",
                passed=passed,
                prerequisites=prerequisites,
                metrics=result.metrics,
                safe_error_code=safe_error_code,
                verifier_version=self.VERIFIER_VERSION,
                actor_user_id=actor_user_id,
            )
        )


class PipecatSpeechTargetProbe:
    """Run finite attended speech checks through the pinned Pipecat adapters.

    Runtime checks prove the exact configured adapter can exchange its bounded
    streaming protocol with the named provider. Attended checks additionally
    prove a hash-bound known-phrase PCM fixture through Soniox and bounded
    playable/cancelled audio through Cartesia. They retain no transcript,
    synthesized audio, response body, or credential.
    """

    def __init__(
        self,
        *,
        crypto: CredentialCrypto,
        connections: ProviderConnectionStore,
        catalog: ProviderCatalogService,
        attended_fixture: AttendedSpeechFixture | None = None,
        timeout_seconds: float = 12.0,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("speech verification timeout must be positive")
        self._crypto = crypto
        self._connections = connections
        self._catalog = catalog
        self._attended_fixture = attended_fixture
        self._timeout_seconds = timeout_seconds

    async def verify(
        self,
        *,
        connection: ProviderConnection,
        descriptor: CatalogTargetDescriptor,
        adapter: SttAdapterDescriptor | TtsAdapterDescriptor,
        verification_kind: Literal["runtime", "voice"],
        cancellation: asyncio.Event,
    ) -> VoiceProbeResult:
        target = descriptor.target
        if (
            not isinstance(adapter, SttAdapterDescriptor | TtsAdapterDescriptor)
            or not descriptor.packaged
        ):
            return VoiceProbeResult(False, {}, "voice.target_not_packaged")
        if (
            connection.connection_kind != "api"
            or connection.provider_id != target.provider_id
            or target.capability not in connection.capabilities
            or connection.status not in {"disconnected", "connected", "error"}
            or not connection.enabled
            or not connection.secret_present
        ):
            return VoiceProbeResult(False, {}, "voice.connection_unavailable")
        if cancellation.is_set():
            return VoiceProbeResult(False, {}, "provider.action_cancelled")
        try:
            record = self._credential_record(connection, target.capability)
            broker = ProviderCredentialBroker(
                self._crypto,
                lambda public_id: self._load_current_record(
                    connection, target.capability, public_id
                ),
            )

            async def consume(view) -> VoiceProbeResult:
                api_key = view.require("api_key")
                if isinstance(target, SttTarget) and (
                    target.provider_id,
                    target.service_id,
                    target.model_id,
                    adapter.adapter_id,
                ) == (
                    "soniox",
                    "soniox.streaming-stt",
                    "stt-rt-v5",
                    "pipecat.soniox.stt",
                ):
                    if verification_kind == "voice":
                        if self._attended_fixture is None:
                            return VoiceProbeResult(
                                False,
                                {},
                                "voice.attended_fixture_unavailable",
                            )
                        return await self._probe_soniox_voice(
                            api_key,
                            cancellation,
                            self._attended_fixture,
                        )
                    return await self._probe_soniox_runtime(api_key, cancellation)
                if isinstance(target, TtsTarget) and (
                    target.provider_id,
                    target.service_id,
                    target.model_id,
                    adapter.adapter_id,
                ) == (
                    "cartesia",
                    "cartesia.websocket-tts",
                    "sonic-3.5",
                    "pipecat.cartesia.tts",
                ):
                    if verification_kind == "voice":
                        return await self._probe_cartesia_voice(
                            api_key,
                            target.voice_id,
                            cancellation,
                        )
                    return await self._probe_cartesia_runtime(
                        api_key,
                        target.voice_id,
                        cancellation,
                    )
                return VoiceProbeResult(False, {}, "voice.target_not_reviewed")

            return await broker.with_secret_async(record.binding, consume)
        except CredentialConsumerError:
            return VoiceProbeResult(False, {}, "voice.credential_unavailable")
        except asyncio.CancelledError:
            raise
        except Exception:
            return VoiceProbeResult(False, {}, "voice.runtime_probe_failed")

    async def _probe_soniox_runtime(
        self,
        api_key: str,
        cancellation: asyncio.Event,
    ) -> VoiceProbeResult:
        from app.voice_runtime.contracts import ResolvedVoiceCredential, SonioxSttRuntimeConfig
        from app.voice_runtime.service_factory import build_stt_service

        service = build_stt_service(
            "soniox.stt",
            SonioxSttRuntimeConfig(),
            ResolvedVoiceCredential(provider_id="soniox", api_key=SecretStr(api_key)),
        )
        started = time.perf_counter()

        async def run_protocol() -> VoiceProbeResult:
            messages = 0
            try:
                await self._await(service._connect_websocket(), cancellation)
                websocket = service._websocket
                if websocket is None:
                    return VoiceProbeResult(False, {}, "voice.provider_connection_failed")
                await self._await(websocket.send(b"\x00\x00" * 1600), cancellation)
                await self._await(websocket.send('{"type":"finalize"}'), cancellation)
                while messages < 4:
                    raw = await self._await(websocket.recv(), cancellation)
                    messages += 1
                    content = json.loads(raw)
                    if content.get("error_code") or content.get("error_message"):
                        return VoiceProbeResult(False, {}, "voice.provider_rejected")
                    if isinstance(content.get("tokens"), list) or content.get("finished") is True:
                        elapsed = (time.perf_counter() - started) * 1000
                        return VoiceProbeResult(
                            True,
                            {
                                "end_to_end_latency_ms": round(elapsed, 3),
                                "stream_chunk_count": messages,
                            },
                            None,
                        )
                return VoiceProbeResult(False, {}, "voice.provider_response_invalid")
            except TimeoutError:
                return VoiceProbeResult(False, {}, "voice.provider_timeout")
            except asyncio.CancelledError:
                return VoiceProbeResult(False, {}, "provider.action_cancelled")
            except Exception:
                return VoiceProbeResult(False, {}, "voice.provider_connection_failed")

        result = await run_protocol()
        cleanup_failed = False
        try:
            await service.cleanup()
        except Exception:
            cleanup_failed = True
        finally:
            service._api_key = ""
        if cleanup_failed and (result.passed or bool(result.metrics)):
            return VoiceProbeResult(False, {}, "voice.runtime_cleanup_failed")
        return result

    async def _probe_soniox_voice(
        self,
        api_key: str,
        cancellation: asyncio.Event,
        fixture: AttendedSpeechFixture,
    ) -> VoiceProbeResult:
        from app.voice_runtime.contracts import ResolvedVoiceCredential, SonioxSttRuntimeConfig
        from app.voice_runtime.service_factory import build_stt_service

        service = build_stt_service(
            "soniox.stt",
            SonioxSttRuntimeConfig(),
            ResolvedVoiceCredential(provider_id="soniox", api_key=SecretStr(api_key)),
        )
        started = time.perf_counter()

        async def run_protocol() -> VoiceProbeResult:
            first_transcript_ms: float | None = None
            messages = 0
            transcript_parts: list[str] = []
            try:
                await self._await(service._connect_websocket(), cancellation)
                websocket = service._websocket
                if websocket is None:
                    return VoiceProbeResult(False, {}, "voice.provider_connection_failed")
                for offset in range(0, len(fixture.pcm_s16le), 3_200):
                    await self._await(
                        websocket.send(fixture.pcm_s16le[offset : offset + 3_200]),
                        cancellation,
                    )
                await self._await(websocket.send('{"type":"finalize"}'), cancellation)
                terminal = False
                while messages < 64 and not terminal:
                    raw = await self._await(websocket.recv(), cancellation)
                    messages += 1
                    content = json.loads(raw)
                    if content.get("error_code") or content.get("error_message"):
                        return VoiceProbeResult(False, {}, "voice.provider_rejected")
                    tokens = content.get("tokens")
                    if not isinstance(tokens, list):
                        continue
                    for token in tokens:
                        if not isinstance(token, dict):
                            return VoiceProbeResult(
                                False,
                                {},
                                "voice.provider_response_invalid",
                            )
                        text = token.get("text")
                        if not isinstance(text, str):
                            return VoiceProbeResult(
                                False,
                                {},
                                "voice.provider_response_invalid",
                            )
                        if text in {"<end>", "<fin>"}:
                            terminal = True
                            continue
                        if token.get("is_final") is True:
                            if first_transcript_ms is None:
                                first_transcript_ms = (time.perf_counter() - started) * 1000
                            transcript_parts.append(text)
                    terminal = terminal or content.get("finished") is True
                normalized = " ".join("".join(transcript_parts).casefold().split())
                matched = bool(normalized) and sha256(normalized.encode("utf-8")).hexdigest() == (
                    fixture.expected_transcript_sha256
                )
                transcript_parts.clear()
                normalized = ""
                elapsed = (time.perf_counter() - started) * 1000
                passed = bool(
                    terminal
                    and matched
                    and first_transcript_ms is not None
                    and first_transcript_ms <= 3_000
                )
                return VoiceProbeResult(
                    passed,
                    {
                        "first_token_latency_ms": round(first_transcript_ms or 0.0, 3),
                        "end_to_end_latency_ms": round(elapsed, 3),
                        "stream_chunk_count": messages,
                        "known_phrase_match": matched,
                        "cleanup_ok": True,
                    },
                    None if passed else "voice.attended_threshold_failed",
                )
            except TimeoutError:
                return VoiceProbeResult(False, {}, "voice.provider_timeout")
            except asyncio.CancelledError:
                return VoiceProbeResult(False, {}, "provider.action_cancelled")
            except Exception:
                return VoiceProbeResult(False, {}, "voice.provider_connection_failed")
            finally:
                transcript_parts.clear()

        result = await run_protocol()
        cleanup_failed = False
        try:
            await service.cleanup()
        except Exception:
            cleanup_failed = True
        finally:
            service._api_key = ""
        if cleanup_failed and (result.passed or bool(result.metrics)):
            return VoiceProbeResult(False, {}, "voice.runtime_cleanup_failed")
        return result

    async def _probe_cartesia_voice(
        self,
        api_key: str,
        voice_id: str,
        cancellation: asyncio.Event,
    ) -> VoiceProbeResult:
        from app.voice_runtime.contracts import CartesiaTtsRuntimeConfig, ResolvedVoiceCredential
        from app.voice_runtime.service_factory import build_tts_service

        config = CartesiaTtsRuntimeConfig(voice_id=voice_id)
        service = build_tts_service(
            "cartesia.websocket-tts",
            config,
            ResolvedVoiceCredential(provider_id="cartesia", api_key=SecretStr(api_key)),
        )
        # Pipecat normally assigns this in ``start()``. These finite probes
        # intentionally connect without mounting a pipeline, so bind the exact
        # configured sample rate before asking Pipecat to build the wire payload.
        service._output_sample_rate = config.sample_rate
        started = time.perf_counter()
        context_id = f"pdo-attended-{uuid.uuid4().hex}"

        async def run_protocol() -> VoiceProbeResult:
            first_audio_ms: float | None = None
            cancel_started: float | None = None
            cancel_latency_ms: float | None = None
            audio_chunks = 0
            sample_bytes = 0
            try:
                await self._await(service._connect_websocket(), cancellation)
                websocket = service._websocket
                if websocket is None:
                    return VoiceProbeResult(False, {}, "voice.provider_connection_failed")
                message = service._build_msg(
                    text=(
                        "PDO attended voice verification checks playable streaming audio "
                        "and bounded interruption cleanup."
                    ),
                    continue_transcript=False,
                    context_id=context_id,
                )
                await self._await(websocket.send(message), cancellation)
                terminal = False
                for _ in range(64):
                    raw = await self._await(websocket.recv(), cancellation)
                    content = json.loads(raw)
                    if content.get("context_id") != context_id:
                        continue
                    message_type = content.get("type")
                    if message_type == "error":
                        return VoiceProbeResult(False, {}, "voice.provider_rejected")
                    if message_type == "chunk":
                        encoded = content.get("data")
                        if not isinstance(encoded, str):
                            return VoiceProbeResult(
                                False,
                                {},
                                "voice.provider_response_invalid",
                            )
                        decoded = base64.b64decode(encoded, validate=True)
                        if not decoded or len(decoded) % 2:
                            return VoiceProbeResult(
                                False,
                                {},
                                "voice.provider_response_invalid",
                            )
                        audio_chunks += 1
                        sample_bytes += len(decoded)
                        if first_audio_ms is None:
                            first_audio_ms = (time.perf_counter() - started) * 1000
                            cancel_started = time.perf_counter()
                            await self._await(
                                websocket.send(
                                    json.dumps({"context_id": context_id, "cancel": True})
                                ),
                                cancellation,
                            )
                    if message_type == "done":
                        terminal = True
                        if cancel_started is not None:
                            cancel_latency_ms = (time.perf_counter() - cancel_started) * 1000
                        break
                elapsed = (time.perf_counter() - started) * 1000
                playable = sample_bytes >= 640
                interrupted = bool(
                    cancel_latency_ms is not None and cancel_latency_ms <= 500
                )
                passed = bool(
                    terminal
                    and playable
                    and interrupted
                    and first_audio_ms is not None
                    and first_audio_ms <= 1_000
                )
                return VoiceProbeResult(
                    passed,
                    {
                        "first_token_latency_ms": round(first_audio_ms or 0.0, 3),
                        "end_to_end_latency_ms": round(elapsed, 3),
                        "cancellation_latency_ms": round(cancel_latency_ms or 0.0, 3),
                        "stream_chunk_count": audio_chunks,
                        "playable_audio_ok": playable,
                        "interruption_ok": interrupted,
                        "cleanup_ok": True,
                    },
                    None if passed else "voice.attended_threshold_failed",
                )
            except TimeoutError:
                return VoiceProbeResult(False, {}, "voice.provider_timeout")
            except asyncio.CancelledError:
                return VoiceProbeResult(False, {}, "provider.action_cancelled")
            except Exception:
                return VoiceProbeResult(False, {}, "voice.provider_connection_failed")

        result = await run_protocol()
        cleanup_failed = False
        try:
            await service.cleanup()
        except Exception:
            cleanup_failed = True
        finally:
            service._api_key = ""
        if cleanup_failed and (result.passed or bool(result.metrics)):
            return VoiceProbeResult(False, {}, "voice.runtime_cleanup_failed")
        return result

    async def _probe_cartesia_runtime(
        self,
        api_key: str,
        voice_id: str,
        cancellation: asyncio.Event,
    ) -> VoiceProbeResult:
        from app.voice_runtime.contracts import CartesiaTtsRuntimeConfig, ResolvedVoiceCredential
        from app.voice_runtime.service_factory import build_tts_service

        config = CartesiaTtsRuntimeConfig(voice_id=voice_id)
        service = build_tts_service(
            "cartesia.websocket-tts",
            config,
            ResolvedVoiceCredential(provider_id="cartesia", api_key=SecretStr(api_key)),
        )
        service._output_sample_rate = config.sample_rate
        started = time.perf_counter()
        context_id = f"pdo-verification-{uuid.uuid4().hex}"

        async def run_protocol() -> VoiceProbeResult:
            first_audio_ms: float | None = None
            audio_chunks = 0
            try:
                await self._await(service._connect_websocket(), cancellation)
                websocket = service._websocket
                if websocket is None:
                    return VoiceProbeResult(False, {}, "voice.provider_connection_failed")
                message = service._build_msg(
                    text="OK.",
                    continue_transcript=False,
                    context_id=context_id,
                )
                await self._await(websocket.send(message), cancellation)
                for _ in range(32):
                    raw = await self._await(websocket.recv(), cancellation)
                    content = json.loads(raw)
                    if content.get("context_id") != context_id:
                        continue
                    message_type = content.get("type")
                    if message_type == "error":
                        return VoiceProbeResult(False, {}, "voice.provider_rejected")
                    if message_type == "chunk":
                        encoded = content.get("data")
                        if not isinstance(encoded, str) or not base64.b64decode(
                            encoded, validate=True
                        ):
                            return VoiceProbeResult(False, {}, "voice.provider_response_invalid")
                        audio_chunks += 1
                        if first_audio_ms is None:
                            first_audio_ms = (time.perf_counter() - started) * 1000
                    if message_type == "done":
                        elapsed = (time.perf_counter() - started) * 1000
                        if audio_chunks == 0:
                            return VoiceProbeResult(False, {}, "voice.provider_response_invalid")
                        metrics: dict[str, int | float | bool] = {
                            "end_to_end_latency_ms": round(elapsed, 3),
                            "stream_chunk_count": audio_chunks,
                        }
                        if first_audio_ms is not None:
                            metrics["first_token_latency_ms"] = round(first_audio_ms, 3)
                        return VoiceProbeResult(True, metrics, None)
                return VoiceProbeResult(False, {}, "voice.provider_response_invalid")
            except TimeoutError:
                return VoiceProbeResult(False, {}, "voice.provider_timeout")
            except asyncio.CancelledError:
                return VoiceProbeResult(False, {}, "provider.action_cancelled")
            except Exception:
                return VoiceProbeResult(False, {}, "voice.provider_connection_failed")

        result = await run_protocol()
        cleanup_failed = False
        try:
            await service.cleanup()
        except Exception:
            cleanup_failed = True
        finally:
            service._api_key = ""
        if cleanup_failed and (result.passed or bool(result.metrics)):
            return VoiceProbeResult(False, {}, "voice.runtime_cleanup_failed")
        return result

    async def _await(self, awaitable, cancellation: asyncio.Event):
        operation = asyncio.create_task(awaitable)
        cancelled = asyncio.create_task(cancellation.wait())
        try:
            done, _ = await asyncio.wait(
                {operation, cancelled},
                timeout=self._timeout_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancelled in done:
                operation.cancel()
                raise asyncio.CancelledError
            if operation not in done:
                operation.cancel()
                raise TimeoutError
            return operation.result()
        finally:
            cancelled.cancel()
            if not operation.done():
                operation.cancel()
            await asyncio.gather(operation, cancelled, return_exceptions=True)

    def _load_current_record(
        self,
        expected: ProviderConnection,
        capability: str,
        public_id: str,
    ) -> CredentialRecord:
        if public_id != expected.public_id:
            raise LookupError("speech provider connection is unavailable")
        current = self._connections.get(expected.organization_id, expected.public_id)
        if current is None or current.version != expected.version:
            raise LookupError("speech provider connection is unavailable")
        return self._credential_record(current, capability)

    def _credential_record(
        self,
        connection: ProviderConnection,
        capability: str,
    ) -> CredentialRecord:
        if (
            connection.connection_kind != "api"
            or connection.status not in {"disconnected", "connected", "error"}
            or not connection.enabled
            or not connection.secret_present
            or capability not in connection.capabilities
        ):
            raise LookupError("speech provider connection is unavailable")
        facts = self._catalog.connection_facts(connection.provider_id)
        auth = facts.auth_methods.get(connection.auth_method_id) if facts is not None else None
        schema = auth.credential_schema if auth is not None else None
        stored = self._connections.load_secret_envelope(
            connection.organization_id,
            connection.public_id,
        )
        if schema is None or stored is None:
            raise LookupError("speech credential is unavailable")
        binding = CredentialBinding(
            connection_public_id=connection.public_id,
            organization_id=connection.organization_id,
            provider_id=connection.provider_id,
            auth_method_id=connection.auth_method_id,
            credential_schema_id=schema.schema_id,
            credential_schema_version=schema.version,
            connection_version=connection.version,
            capability=capability,
            adapter_id="credential-envelope",
        )
        return CredentialRecord(binding=binding, schema=schema, envelope=stored.envelope)
