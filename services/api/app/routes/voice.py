from __future__ import annotations

import base64
import binascii
import json
from typing import Any
from urllib.parse import urlencode
import urllib.error
import urllib.request

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth.deps import current_session
from app.session_scope import SessionScopeError, build_session_scope
from app.voice_policy import require_voice_capability, voice_runtime_status


router = APIRouter(tags=["voice"])

DEEPGRAM_LISTEN_URL = "https://api.deepgram.com/v1/listen"
DEEPGRAM_SPEAK_URL = "https://api.deepgram.com/v1/speak"


def deepgram_audio_content_type(mime_type: str) -> str:
    normalized = (mime_type or "audio/webm").split(";", 1)[0].strip().lower()
    if normalized in {"audio/wave", "audio/x-wav"}:
        return "audio/wav"
    return normalized or "audio/webm"


def voice_audio_mime_allowed(mime_type: str, allowed_mime_types: list[str]) -> bool:
    allowed = {item.strip().lower() for item in allowed_mime_types if item.strip()}
    actual = (mime_type or "").strip().lower()
    container = deepgram_audio_content_type(actual)
    return actual in allowed or container in allowed


def deepgram_request_timed_out(exc: object) -> bool:
    reason = getattr(exc, "reason", None)
    return (
        isinstance(exc, TimeoutError)
        or isinstance(reason, TimeoutError)
        or "timed out" in str(exc).lower()
        or "timed out" in str(reason).lower()
    )


def clean_deepgram_terms(terms: list[str]) -> list[str]:
    return [term.strip() for term in terms if term.strip()][:50]


def deepgram_keyterm_prompting_supported(model: str) -> bool:
    normalized = model.strip().lower()
    return normalized == "nova-3" or normalized.startswith("nova-3-") or normalized.startswith("flux")


def deepgram_provider_failure_detail(exc: object, action: str) -> str:
    status = getattr(exc, "code", None)
    body = ""
    if hasattr(exc, "read"):
        try:
            raw = exc.read()
            body = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        except Exception:
            body = ""
    body = body.strip()
    provider_message = ""
    if body:
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict):
                for key in ("err_msg", "message", "detail", "error"):
                    value = parsed.get(key)
                    if isinstance(value, str) and value.strip():
                        provider_message = value.strip()
                        break
            if not provider_message:
                provider_message = body
        except Exception:
            provider_message = body
    suffix = f" Deepgram status {status}." if status else ""
    if provider_message:
        suffix = f"{suffix} {provider_message[:500]}".strip()
    return f"Deepgram {action} failed.{(' ' + suffix) if suffix else ''}"


class VoiceTranscribeRequest(BaseModel):
    organization_public_id: str = Field(default="", max_length=120)
    project_public_id: str = Field(default="", max_length=120)
    session_hash: str = Field(default="", max_length=160)
    audio_base64: str = Field(min_length=1)
    mime_type: str = Field(default="audio/webm", max_length=120)
    model: str = Field(default="nova-3", max_length=80)
    smart_format: bool = True
    language: str | None = Field(default=None, max_length=32)
    keyterms: list[str] = Field(default_factory=list, max_length=50)
    client_recording_id: str | None = Field(default=None, max_length=120)


class VoiceSpeakRequest(BaseModel):
    organization_public_id: str = Field(default="", max_length=120)
    project_public_id: str = Field(default="", max_length=120)
    session_hash: str = Field(default="", max_length=160)
    text: str = Field(min_length=1, max_length=5000)
    model: str = Field(default="aura-2-thalia-en", max_length=120)
    message_id: str = Field(default="", max_length=120)
    idempotency_key: str = Field(default="", max_length=160)


def require_payload_session_scope(
    request: Request,
    payload: VoiceTranscribeRequest | VoiceSpeakRequest,
    session: dict[str, Any],
) -> None:
    if (
        not payload.organization_public_id.strip()
        or not payload.project_public_id.strip()
        or not payload.session_hash.strip()
    ):
        raise HTTPException(
            status_code=400,
            detail=(
                "organization_public_id, project_public_id, and session_hash are required"
            ),
        )
    try:
        build_session_scope(
            request.app.state.identity_store,
            user_id=session["user_id"],
            organization_public_id=payload.organization_public_id,
            project_public_id=payload.project_public_id,
            session_hash=payload.session_hash,
        )
    except SessionScopeError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc


@router.post("/api/voice/transcribe")
async def transcribe_voice_sample(
    payload: VoiceTranscribeRequest,
    request: Request,
    session: dict[str, Any] = Depends(current_session),
) -> dict[str, Any]:
    require_payload_session_scope(request, payload, session)
    policy = require_voice_capability(request, "pdo.chat", "stt")
    stt_config = policy.config.get("stt", {})
    allowed_mime_types = stt_config.get("allowed_mime_types") or []
    if allowed_mime_types and not voice_audio_mime_allowed(payload.mime_type, allowed_mime_types):
        raise HTTPException(status_code=415, detail="voice audio mime type is not allowed")
    if len(payload.audio_base64) > int(stt_config.get("max_audio_base64_chars", 20_000_000)):
        raise HTTPException(status_code=413, detail="voice audio is too large")

    try:
        audio = base64.b64decode(payload.audio_base64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(status_code=400, detail="voice audio is not valid base64") from exc
    if len(audio) > int(stt_config.get("max_audio_bytes", 10_000_000)):
        raise HTTPException(status_code=413, detail="voice audio is too large")

    effective_payload = payload.model_copy(
        update={
            "model": stt_config.get("model", payload.model),
            "smart_format": stt_config.get("smart_format", payload.smart_format),
            "language": stt_config.get("language", payload.language),
            "keyterms": stt_config.get("keyterms", payload.keyterms),
        }
    )
    try:
        response = request_deepgram_transcription(policy.provider_key, effective_payload, audio)
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover - network failure shape is unit-tested by monkeypatch
        raise HTTPException(status_code=502, detail="deepgram transcription failed") from exc

    result = deepgram_transcript_from_response(response)
    result["provider"] = "deepgram"
    result["model"] = effective_payload.model
    result["config_revision_id"] = policy.config_revision_id
    return result


@router.get("/api/voice/status")
async def get_voice_status(
    request: Request,
    surface: str = "pdo.chat",
    _session: dict[str, Any] = Depends(current_session),
) -> dict[str, Any]:
    return voice_runtime_status(request, surface)


@router.post("/api/voice/speak")
async def synthesize_voice_sample(
    payload: VoiceSpeakRequest,
    request: Request,
    session: dict[str, Any] = Depends(current_session),
) -> dict[str, Any]:
    require_payload_session_scope(request, payload, session)
    if not payload.message_id.strip() or not payload.idempotency_key.strip():
        raise HTTPException(status_code=400, detail="message_id and idempotency_key are required")
    policy = require_voice_capability(request, "pdo.chat", "tts")
    tts_config = policy.config.get("tts", {})
    max_text_chars = int(tts_config.get("max_text_chars", 5000))
    if len(payload.text) > max_text_chars:
        raise HTTPException(status_code=413, detail="voice text is too large")
    effective_payload = payload.model_copy(update={"model": tts_config.get("model", payload.model)})
    try:
        audio, content_type = request_deepgram_speech(policy.provider_key, effective_payload)
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover - network failure shape is unit-tested by monkeypatch
        raise HTTPException(status_code=502, detail="deepgram speech synthesis failed") from exc
    return {
        "audio_base64": base64.b64encode(audio).decode("ascii"),
        "content_type": content_type,
        "model": effective_payload.model,
        "provider": "deepgram",
        "request_id": None,
        "config_revision_id": policy.config_revision_id,
    }


def request_deepgram_transcription(
    api_key: str,
    payload: VoiceTranscribeRequest,
    audio: bytes,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "model": payload.model,
        "smart_format": str(payload.smart_format).lower(),
    }
    if payload.language:
        params["language"] = payload.language
    if deepgram_keyterm_prompting_supported(payload.model):
        keyterms = clean_deepgram_terms(payload.keyterms)
        if keyterms:
            params["keyterm"] = keyterms
    request = urllib.request.Request(
        f"{DEEPGRAM_LISTEN_URL}?{urlencode(params, doseq=True)}",
        method="POST",
        data=audio,
        headers={
            "Authorization": f"Token {api_key}",
            "Content-Type": deepgram_audio_content_type(payload.mime_type),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="deepgram transcription timed out") from exc
    except urllib.error.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=deepgram_provider_failure_detail(exc, "transcription"),
        ) from exc
    except urllib.error.URLError as exc:
        if deepgram_request_timed_out(exc):
            raise HTTPException(status_code=504, detail="deepgram transcription timed out") from exc
        raise HTTPException(status_code=502, detail="deepgram transcription failed") from exc


def request_deepgram_speech(api_key: str, payload: VoiceSpeakRequest) -> tuple[bytes, str]:
    body = json.dumps({"text": payload.text}).encode("utf-8")
    request = urllib.request.Request(
        f"{DEEPGRAM_SPEAK_URL}?{urlencode({'model': payload.model})}",
        method="POST",
        data=body,
        headers={
            "Authorization": f"Token {api_key}",
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            content_type = response.headers.get("Content-Type") or "audio/mpeg"
            return response.read(), content_type
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail="deepgram speech synthesis timed out") from exc
    except urllib.error.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=deepgram_provider_failure_detail(exc, "speech synthesis"),
        ) from exc
    except urllib.error.URLError as exc:
        if deepgram_request_timed_out(exc):
            raise HTTPException(status_code=504, detail="deepgram speech synthesis timed out") from exc
        raise HTTPException(status_code=502, detail="deepgram speech synthesis failed") from exc


def deepgram_transcript_from_response(response: dict[str, Any]) -> dict[str, Any]:
    alternatives = (
        response.get("results", {})
        .get("channels", [{}])[0]
        .get("alternatives", [{}])
    )
    primary = alternatives[0] if alternatives else {}
    metadata = response.get("metadata", {})
    return {
        "transcript": str(primary.get("transcript") or ""),
        "confidence": primary.get("confidence"),
        "duration": metadata.get("duration"),
        "request_id": metadata.get("request_id"),
        "raw": response,
    }
