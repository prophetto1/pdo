"""Role-aware Cartesia TTS construction through canonical provider authority."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TypeVar

from pydantic import SecretStr

from app.provider_credentials import CredentialBinding, ProviderCredentialBroker
from app.provider_resolution import (
    ProviderConnectionResolver,
    ResolvedSpeechBinding,
    ResolverContext,
)
from app.schemas.provider_connections import TtsTarget
from app.voice_runtime.contracts import (
    CartesiaTtsRuntimeConfig,
    ResolvedVoiceCredential,
    VoiceRuntimeError,
)
from app.voice_runtime.service_factory import build_tts_service
from app.voice_runtime.contracts import (
    add_voice_counter,
    set_voice_span_result,
    voice_span,
)


_T = TypeVar("_T")
CredentialBindingForSpeech = Callable[[ResolvedSpeechBinding], CredentialBinding]
TtsServiceConsumer = Callable[[object, ResolvedSpeechBinding], Awaitable[_T]]


class PipecatTtsFactory:
    """Resolve ``voice.synthesis`` and instantiate one reviewed static adapter."""

    def __init__(
        self,
        *,
        resolver: ProviderConnectionResolver,
        credential_broker: ProviderCredentialBroker,
        credential_binding_for: CredentialBindingForSpeech,
    ) -> None:
        self._resolver = resolver
        self._credential_broker = credential_broker
        self._credential_binding_for = credential_binding_for

    async def with_service(
        self,
        context: ResolverContext,
        consumer: TtsServiceConsumer[_T],
        *,
        speed: float = 1.0,
    ) -> _T:
        attrs = {
            "voice.capability": "tts",
            "voice.provider_id": "cartesia",
            "voice.service_id": "cartesia.websocket-tts",
            "voice.model_id": "sonic-3.5",
            "voice.role_id": "voice.synthesis",
            "voice.transport": "websocket",
            "voice.role_revision_present": (
                context.expected_service_role_assignment_version is not None
            ),
        }
        with voice_span("voice.tts.stream", attrs) as span:
            try:
                if (
                    context.purpose != "speech.construct"
                    or context.harness_id != "pipecat-tts"
                    or context.expected_service_role_assignment_version is None
                ):
                    raise VoiceRuntimeError("The TTS construction context is invalid.")
                role = self._resolver.resolve_service_role(context, "voice.synthesis")
                speech = role.speech_binding
                if (
                    speech is None
                    or role.capability != "tts"
                    or role.assignment_version != context.expected_service_role_assignment_version
                ):
                    raise VoiceRuntimeError("The synthesis Service Role binding is invalid.")
                target = speech.target
                if not isinstance(target, TtsTarget) or (
                    target.provider_id,
                    target.service_id,
                    target.model_id,
                    speech.adapter_id,
                ) != (
                    "cartesia",
                    "cartesia.websocket-tts",
                    "sonic-3.5",
                    "pipecat.cartesia.tts",
                ):
                    raise VoiceRuntimeError(
                        "The synthesis target is not a reviewed packaged adapter."
                    )
                credential_binding = self._credential_binding_for(speech)
                _validate_credential_binding(speech, credential_binding)
            except VoiceRuntimeError:
                reason = "voice.service_role_rejected"
                set_voice_span_result(span, result="rejected", reason_code=reason)
                add_voice_counter(
                    "pdo.voice.service_role.rejections",
                    attrs={
                        "voice.capability": "tts",
                        "voice.role_id": "voice.synthesis",
                        "voice.result": "rejected",
                        "voice.reason_code": reason,
                    },
                )
                raise

            async def use_secret(view):
                service = build_tts_service(
                    "cartesia.websocket-tts",
                    CartesiaTtsRuntimeConfig(voice_id=target.voice_id, speed=speed),
                    ResolvedVoiceCredential(
                        provider_id="cartesia",
                        api_key=SecretStr(view.require("api_key")),
                    ),
                )
                try:
                    return await consumer(service, speech)
                finally:
                    await service.cleanup()
                    service._api_key = ""

            result = await self._credential_broker.with_secret_async(
                credential_binding,
                use_secret,
            )
            set_voice_span_result(span, result="completed")
            return result


def _validate_credential_binding(
    speech: ResolvedSpeechBinding,
    credential: CredentialBinding,
) -> None:
    if (
        credential.organization_id != speech.organization_id
        or credential.connection_public_id != speech.connection_public_id
        or credential.connection_version != speech.connection_version
        or credential.provider_id != speech.target.provider_id
        or credential.capability != "tts"
        or credential.adapter_id != "credential-envelope"
    ):
        raise VoiceRuntimeError("The speech credential binding is stale.")
