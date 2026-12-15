"""Role-aware Soniox construction through canonical provider authority."""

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
from app.schemas.provider_connections import SttTarget
from app.voice_runtime.contracts import (
    ResolvedVoiceCredential,
    SonioxSttRuntimeConfig,
    VoiceRuntimeError,
)
from app.voice_runtime.service_factory import build_stt_service
from app.voice_runtime.contracts import (
    add_voice_counter,
    set_voice_span_result,
    voice_span,
)


_T = TypeVar("_T")
CredentialBindingForSpeech = Callable[[ResolvedSpeechBinding], CredentialBinding]
SonioxServiceConsumer = Callable[[object, ResolvedSpeechBinding], Awaitable[_T]]


class SonioxSttFactory:
    """Resolve ``voice.transcription`` and keep its secret scoped to service use."""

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
        consumer: SonioxServiceConsumer[_T],
    ) -> _T:
        attrs = {
            "voice.capability": "stt",
            "voice.provider_id": "soniox",
            "voice.service_id": "soniox.streaming-stt",
            "voice.model_id": "stt-rt-v5",
            "voice.role_id": "voice.transcription",
            "voice.transport": "websocket",
            "voice.role_revision_present": (
                context.expected_service_role_assignment_version is not None
            ),
        }
        with voice_span("voice.stt.stream", attrs) as span:
            try:
                if (
                    context.purpose != "speech.construct"
                    or context.harness_id != "pipecat-stt"
                    or context.expected_service_role_assignment_version is None
                ):
                    raise VoiceRuntimeError("The Soniox construction context is invalid.")
                role = self._resolver.resolve_service_role(context, "voice.transcription")
                speech = role.speech_binding
                if (
                    speech is None
                    or role.capability != "stt"
                    or role.assignment_version != context.expected_service_role_assignment_version
                ):
                    raise VoiceRuntimeError("The Soniox Service Role binding is invalid.")
                target = speech.target
                if not isinstance(target, SttTarget) or (
                    target.provider_id,
                    target.service_id,
                    target.model_id,
                    speech.adapter_id,
                ) != (
                    "soniox",
                    "soniox.streaming-stt",
                    "stt-rt-v5",
                    "pipecat.soniox.stt",
                ):
                    raise VoiceRuntimeError("The Soniox target is not the reviewed live target.")
                credential_binding = self._credential_binding_for(speech)
                _validate_credential_binding(speech, credential_binding)
            except VoiceRuntimeError:
                reason = "voice.service_role_rejected"
                set_voice_span_result(span, result="rejected", reason_code=reason)
                add_voice_counter(
                    "pdo.voice.service_role.rejections",
                    attrs={
                        "voice.capability": "stt",
                        "voice.role_id": "voice.transcription",
                        "voice.result": "rejected",
                        "voice.reason_code": reason,
                    },
                )
                raise

            async def use_secret(view):
                service = build_stt_service(
                    "soniox.stt",
                    SonioxSttRuntimeConfig(),
                    ResolvedVoiceCredential(
                        provider_id="soniox",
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
        or credential.capability != "stt"
        or credential.adapter_id != "credential-envelope"
    ):
        raise VoiceRuntimeError("The speech credential binding is stale.")
