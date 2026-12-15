from __future__ import annotations

from pathlib import Path

from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.soniox.stt import SonioxSTTService

from app.voice_runtime.contracts import (
    CartesiaTtsRuntimeConfig,
    NeuTtsRuntimeConfig,
    ResolvedVoiceCredential,
    SonioxSttRuntimeConfig,
    VoiceRuntimeError,
)
from app.voice_runtime.cartesia import construct_cartesia_tts_service
from app.voice_runtime.neutts_service import PdoNeuTTSService, construct_neutts_tts_service
from app.voice_runtime.soniox import (
    construct_soniox_stt_service,
)


SONIOX_STT_SERVICE_ID = "soniox.stt"
CARTESIA_TTS_SERVICE_ID = "cartesia.websocket-tts"
NEUTTS_LOCAL_TTS_SERVICE_ID = "neutts.local"


def build_stt_service(
    service_id: str,
    config: SonioxSttRuntimeConfig,
    credential: ResolvedVoiceCredential,
) -> SonioxSTTService:
    """Construct one supported STT service using finite dispatch only."""

    if service_id != SONIOX_STT_SERVICE_ID:
        raise VoiceRuntimeError(f"STT service {service_id!r} is not supported.")
    if not isinstance(config, SonioxSttRuntimeConfig) or config.service_id != service_id:
        raise VoiceRuntimeError("The STT runtime configuration is invalid.")
    if not isinstance(credential, ResolvedVoiceCredential):
        raise VoiceRuntimeError("The STT credential is invalid.")
    return construct_soniox_stt_service(config, credential)


def build_tts_service(
    service_id: str,
    config: CartesiaTtsRuntimeConfig,
    credential: ResolvedVoiceCredential,
) -> CartesiaTTSService:
    """Construct one supported TTS service using finite dispatch only."""

    if service_id != CARTESIA_TTS_SERVICE_ID:
        raise VoiceRuntimeError(f"TTS service {service_id!r} is not supported.")
    if not isinstance(config, CartesiaTtsRuntimeConfig) or config.service_id != service_id:
        raise VoiceRuntimeError("The TTS runtime configuration is invalid.")
    if not isinstance(credential, ResolvedVoiceCredential):
        raise VoiceRuntimeError("The TTS credential is invalid.")
    return construct_cartesia_tts_service(config, credential)


def build_local_tts_service(
    service_id: str,
    config: NeuTtsRuntimeConfig,
    *,
    data_dir: Path,
) -> PdoNeuTTSService:
    """Construct PDO's one private local TTS service through finite dispatch."""

    if service_id != NEUTTS_LOCAL_TTS_SERVICE_ID:
        raise VoiceRuntimeError(f"Local TTS service {service_id!r} is not supported.")
    if not isinstance(config, NeuTtsRuntimeConfig) or config.service_id != service_id:
        raise VoiceRuntimeError("The local TTS runtime configuration is invalid.")
    return construct_neutts_tts_service(config, data_dir=data_dir)
