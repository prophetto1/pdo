import { pdoJson } from '@/lib/pdo-api'

export type VoiceSurface = 'pdo.chat'

export type VoiceTranscribePayload = {
  organization_public_id: string
  project_public_id: string
  session_hash: string
  audio_base64: string
  mime_type: string
  client_recording_id?: string | null
}

export type VoiceTranscribeResult = {
  transcript: string
  confidence: number | null
  duration: number | null
  request_id: string | null
  provider: 'deepgram'
  model: string
  config_revision_id: string | null
  raw: unknown
}

export type VoiceSpeakPayload = {
  organization_public_id: string
  project_public_id: string
  session_hash: string
  text: string
  model: string
  message_id: string
  idempotency_key: string
}

export type VoiceSpeakResult = {
  audio_base64: string
  content_type: string
  model: string
  provider: 'deepgram'
  request_id: string | null
  config_revision_id: string | null
}

export type VoiceCapabilityReadiness = {
  available: boolean
  reason: string | null
}

export type VoiceRuntimeStatus = {
  surface: VoiceSurface
  mode: 'disabled' | 'stt'
  enabled_surfaces: VoiceSurface[]
  provider: { id: 'deepgram'; label: string; capabilities: string[] }
  provider_key_configured: boolean
  config_revision_id: string | null
  capabilities: {
    stt: VoiceCapabilityReadiness
    tts: VoiceCapabilityReadiness
  }
  stt: {
    model: string
    language: string | null
    smart_format: boolean
    keyterms: string[]
    prompt: string
    max_audio_base64_chars: number
    max_audio_bytes: number
    max_recording_seconds: number
    allowed_mime_types: string[]
  }
  tts: {
    model: string
    output_format: string
    max_text_chars: number
  }
  agent: {
    thinking_model: string
    playback_policy: 'manual' | 'automatic' | 'off'
    spoken_responses_default: boolean
    greeting_enabled: boolean
    greeting: string
    system_prompt: string
  }
}

export function getVoiceStatus(surface: VoiceSurface): Promise<VoiceRuntimeStatus> {
  return pdoJson<VoiceRuntimeStatus>(`/api/voice/status?surface=${encodeURIComponent(surface)}`)
}

export function transcribeVoiceSample(payload: VoiceTranscribePayload): Promise<VoiceTranscribeResult> {
  return pdoJson<VoiceTranscribeResult>('/api/voice/transcribe', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export function synthesizeVoiceSample(payload: VoiceSpeakPayload): Promise<VoiceSpeakResult> {
  return pdoJson<VoiceSpeakResult>('/api/voice/speak', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}
