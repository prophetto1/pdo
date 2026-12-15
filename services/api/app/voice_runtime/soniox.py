from __future__ import annotations

from pipecat.services.soniox.stt import SonioxSTTService
from pipecat.transcriptions.language import Language

from app.voice_runtime.contracts import (
    ResolvedVoiceCredential,
    SonioxSttRuntimeConfig,
    VoiceRuntimeError,
)


def _require_soniox_api_key(credential: ResolvedVoiceCredential) -> str:
    if credential.provider_id != "soniox":
        raise VoiceRuntimeError("The credential provider is not valid for Soniox.")

    api_key = credential.api_key.get_secret_value()
    if not api_key:
        raise VoiceRuntimeError("The Soniox credential is empty.")
    return api_key


def construct_soniox_stt_service(
    config: SonioxSttRuntimeConfig,
    credential: ResolvedVoiceCredential,
) -> SonioxSTTService:
    """Construct the pinned Pipecat Soniox STT service without connecting it."""

    api_key = _require_soniox_api_key(credential)
    try:
        settings = SonioxSTTService.Settings(
            model=config.model,
            language_hints=[Language.EN],
            language_hints_strict=config.language_hints_strict,
        )
        return SonioxSTTService(
            api_key=api_key,
            sample_rate=config.sample_rate,
            audio_format="pcm_s16le",
            num_channels=1,
            vad_force_turn_endpoint=config.vad_force_turn_endpoint,
            should_interrupt=config.should_interrupt,
            settings=settings,
        )
    except VoiceRuntimeError:
        raise
    except Exception:
        raise VoiceRuntimeError("The Soniox STT service could not be constructed.") from None
    finally:
        api_key = ""
