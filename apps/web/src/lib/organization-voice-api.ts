import { getCsrfToken, pdoApiUrl, pdoFetch, pdoJson } from '@/lib/pdo-api'

import type {
  VoiceAssignmentVersions,
  VoiceDefaultResponse,
  VoiceDefaultUpdateRequest,
  VoiceProfileBehaviorV1,
  VoiceProfileCreateRequest,
  VoiceProfilePage,
  VoiceProfilePatchRequest,
  VoiceProfileResponse,
  VoiceSessionCreateResponse,
  VoiceSessionReconnect,
  VoiceSessionStopResponse,
} from '../../../../packages/provider-catalog/generated/contracts/provider-api.v1.generated'

export type VoiceCatalogCapability = 'stt' | 'tts'

export type VoiceCatalogInventory = {
  identity_id: string
  display_name: string
  identity_kind: string
  tier: string
  integration_disposition: string
  reason_code: string
  maintainer: string
  release_present: boolean
  later_source_present: boolean
  docs_present: boolean
  factory_mapped: boolean
  packaged: boolean
  dependency_profiles: string[]
  factory_adapter_ids: string[]
}

export type VoiceCatalogTarget = {
  target: {
    capability: VoiceCatalogCapability
    provider_id: string
    service_id: string
    model_id: string
    voice_id?: string
    settings_revision?: string
  } | null
  target_fingerprint: string
  descriptor: Record<string, unknown> & { inventory?: VoiceCatalogInventory }
  descriptor_revision: string
  adapter_id: string | null
  identity_id?: string
  tier?: string
  integration_disposition?: string
  cataloged: boolean
  factory_mapped?: boolean
  packaged: boolean
  connected: boolean
  target_enabled: boolean
  runtime_verified: boolean
  voice_verified: boolean
  selectable: boolean
  reason_codes: string[]
}

export type VoiceCatalogPage = {
  items: VoiceCatalogTarget[]
  next_cursor: string | null
  composition_revision: string
  component_revisions: Record<string, string | null>
}

export type VoiceAppearance = 'bars' | 'circle' | 'cloud'
export type VoiceSessionStatus =
  | 'awaiting_offer'
  | 'connecting'
  | 'active'
  | 'reconnecting'
  | 'stopped'
  | 'failed'

export type VoiceProfileSnapshot = {
  public_id: string
  revision: number
  behavior: VoiceProfileBehaviorV1
}

export type VoiceSession = Omit<VoiceSessionCreateResponse, 'voice_profile' | 'status'> & {
  status: VoiceSessionStatus | string
  voice_profile: VoiceProfileSnapshot
}

export type VoiceSessionCreated = VoiceSession

export type VoiceSessionScope = {
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
}

export type VoiceProfileVerificationEvent =
  | {
      event: 'started'
      profile_public_id: string
      profile_revision: number
    }
  | {
      event: 'measurement'
      first_transcript_latency_ms: number
      first_audio_latency_ms: number
      cancellation_latency_ms: number
      session_affinity_turns: number
    }
  | {
      event: 'passed' | 'failed'
      verification_public_id: string
      safe_reason?: string
    }

export type {
  VoiceAssignmentVersions,
  VoiceDefaultResponse,
  VoiceDefaultUpdateRequest,
  VoiceProfileBehaviorV1,
  VoiceProfileCreateRequest,
  VoiceProfilePage,
  VoiceProfilePatchRequest,
  VoiceProfileResponse,
  VoiceSessionReconnect,
}

function requiredSegment(value: string, name: string) {
  const normalized = value.trim()
  if (!normalized) throw new Error(`${name} is required.`)
  return encodeURIComponent(normalized)
}

function organizationVoiceRoot(organizationPublicId: string) {
  return `/api/organizations/${requiredSegment(organizationPublicId, 'organizationPublicId')}/voice`
}

function voiceSessionRoot(scope: VoiceSessionScope) {
  return [
    '/api/organizations',
    requiredSegment(scope.organizationPublicId, 'organizationPublicId'),
    'projects',
    requiredSegment(scope.projectPublicId, 'projectPublicId'),
    'sessions',
    requiredSegment(scope.sessionHash, 'sessionHash'),
    'voice-sessions',
  ].join('/')
}

export function getOrganizationVoiceCatalog(
  organizationPublicId: string,
  capability: VoiceCatalogCapability,
  options: { cursor?: string; limit?: number; query?: string; showUnavailable?: boolean } = {},
): Promise<VoiceCatalogPage> {
  const params = new URLSearchParams()
  if (options.cursor) params.set('cursor', options.cursor)
  if (options.limit) params.set('limit', String(options.limit))
  if (options.query) params.set('query', options.query)
  if (options.showUnavailable) params.set('show_unavailable', 'true')
  const suffix = params.size ? `?${params.toString()}` : ''
  return pdoJson<VoiceCatalogPage>(
    `${organizationVoiceRoot(organizationPublicId)}/catalog/${capability}${suffix}`,
  )
}

export function listVoiceProfiles(organizationPublicId: string) {
  return pdoJson<VoiceProfilePage>(`${organizationVoiceRoot(organizationPublicId)}/profiles`)
}

export function createVoiceProfile(
  organizationPublicId: string,
  input: VoiceProfileCreateRequest,
) {
  return pdoJson<VoiceProfileResponse>(`${organizationVoiceRoot(organizationPublicId)}/profiles`, {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

export function patchVoiceProfile(
  organizationPublicId: string,
  profilePublicId: string,
  input: VoiceProfilePatchRequest,
) {
  return pdoJson<VoiceProfileResponse>(
    `${organizationVoiceRoot(organizationPublicId)}/profiles/${requiredSegment(profilePublicId, 'profilePublicId')}`,
    { method: 'PATCH', body: JSON.stringify(input) },
  )
}

export function deleteVoiceProfile(
  organizationPublicId: string,
  profilePublicId: string,
  expectedRevision: number,
) {
  const params = new URLSearchParams({ expected_revision: String(expectedRevision) })
  return pdoJson<void>(
    `${organizationVoiceRoot(organizationPublicId)}/profiles/${requiredSegment(profilePublicId, 'profilePublicId')}?${params.toString()}`,
    { method: 'DELETE' },
  )
}

export function setDefaultVoiceProfile(
  organizationPublicId: string,
  input: VoiceDefaultUpdateRequest,
) {
  return pdoJson<VoiceDefaultResponse>(
    `${organizationVoiceRoot(organizationPublicId)}/default-profile`,
    { method: 'PUT', body: JSON.stringify(input) },
  )
}

function parseVerificationEvent(raw: string): VoiceProfileVerificationEvent | null {
  const data = raw
    .split(/\r?\n/)
    .filter((line) => line.startsWith('data:'))
    .map((line) => line.slice(5).trimStart())
    .join('\n')
  if (!data) return null
  const value = JSON.parse(data) as VoiceProfileVerificationEvent
  if (!['started', 'measurement', 'passed', 'failed'].includes(value.event)) {
    throw new Error('Voice Profile verification returned an unknown event.')
  }
  return value
}

export async function verifyVoiceProfile(
  organizationPublicId: string,
  profilePublicId: string,
  expectedProfileRevision: number,
  onEvent: (event: VoiceProfileVerificationEvent) => void,
  signal?: AbortSignal,
) {
  const path = `${organizationVoiceRoot(organizationPublicId)}/profiles/${requiredSegment(profilePublicId, 'profilePublicId')}/verify`
  const response = await pdoFetch(path, {
    method: 'POST',
    headers: { Accept: 'text/event-stream', 'Content-Type': 'application/json' },
    body: JSON.stringify({ expected_profile_revision: expectedProfileRevision }),
    signal,
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null) as { code?: string; message?: string } | null
    throw new Error(payload?.message || payload?.code || `Verification failed with ${response.status}.`)
  }
  if (!response.body) throw new Error('Voice Profile verification stream is unavailable.')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const { done, value } = await reader.read()
    buffer += decoder.decode(value, { stream: !done })
    const frames = buffer.split(/\r?\n\r?\n/)
    buffer = frames.pop() ?? ''
    for (const frame of frames) {
      const event = parseVerificationEvent(frame)
      if (event) onEvent(event)
    }
    if (done) break
  }
  const finalEvent = parseVerificationEvent(buffer)
  if (finalEvent) onEvent(finalEvent)
}

export function createVoiceSession(
  scope: VoiceSessionScope,
  input: {
    runtimeSessionPublicId: string
    agentPublicId: string
    voiceProfilePublicId: string
    expectedVoiceProfileRevision: number
  },
) {
  return pdoJson<VoiceSessionCreated>(voiceSessionRoot(scope), {
    method: 'POST',
    body: JSON.stringify({
      runtime_session_public_id: input.runtimeSessionPublicId,
      agent_public_id: input.agentPublicId,
      voice_profile_public_id: input.voiceProfilePublicId,
      expected_voice_profile_revision: input.expectedVoiceProfileRevision,
    }),
  })
}

export function reconnectVoiceSession(
  scope: VoiceSessionScope,
  voiceSessionPublicId: string,
  input: VoiceSessionReconnect,
) {
  return pdoJson<VoiceSessionCreated>(
    `${voiceSessionRoot(scope)}/${requiredSegment(voiceSessionPublicId, 'voiceSessionPublicId')}/reconnect`,
    { method: 'POST', body: JSON.stringify(input) },
  )
}

export function voiceOfferRequest(session: VoiceSessionCreated) {
  const headers = new Headers({
    'Content-Type': 'application/json',
    'X-PDO-Voice-Offer-Token': session.offer_token,
  })
  const csrf = getCsrfToken()
  if (csrf) headers.set('X-CSRF-Token', csrf)
  return new Request(pdoApiUrl(session.offer_endpoint), {
    method: 'POST',
    credentials: 'include',
    mode: 'cors',
    headers,
  })
}

export function stopVoiceSession(scope: VoiceSessionScope, voiceSessionPublicId: string) {
  return pdoJson<VoiceSessionStopResponse>(
    `${voiceSessionRoot(scope)}/${requiredSegment(voiceSessionPublicId, 'voiceSessionPublicId')}`,
    { method: 'DELETE' },
  )
}
