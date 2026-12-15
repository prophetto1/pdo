from __future__ import annotations

from pipecat.services.cartesia.tts import CartesiaTTSService, GenerationConfig
from pipecat.transcriptions.language import Language

from app.voice_runtime.contracts import (
    CartesiaTtsRuntimeConfig,
    ResolvedVoiceCredential,
    VoiceRuntimeError,
)


def _require_cartesia_api_key(credential: ResolvedVoiceCredential) -> str:
    if credential.provider_id != "cartesia":
        raise VoiceRuntimeError("The credential provider is not valid for Cartesia.")
    api_key = credential.api_key.get_secret_value()
    if not api_key:
        raise VoiceRuntimeError("The Cartesia credential is empty.")
    return api_key


def construct_cartesia_tts_service(
    config: CartesiaTtsRuntimeConfig,
    credential: ResolvedVoiceCredential,
) -> CartesiaTTSService:
    """Construct the pinned Cartesia WebSocket service without connecting it."""

    api_key = _require_cartesia_api_key(credential)
    try:
        settings = CartesiaTTSService.Settings(
            model=config.model,
            voice=config.voice_id,
            language=Language.EN,
            generation_config=GenerationConfig(speed=config.speed),
        )
        return CartesiaTTSService(
            api_key=api_key,
            sample_rate=config.sample_rate,
            encoding=config.encoding,
            container=config.container,
            settings=settings,
        )
    except VoiceRuntimeError:
        raise
    except Exception:
        raise VoiceRuntimeError("The Cartesia TTS service could not be constructed.") from None
    finally:
        api_key = ""
