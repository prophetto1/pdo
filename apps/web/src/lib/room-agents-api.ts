import { pdoJson } from '@/lib/pdo-api'

/** Seat process kind — true Online work seats are cli or bridge. */
export type RoomSeatKind = 'cli' | 'bridge' | 'ack' | ''

/** Live agent instance from GET /api/status; available means agent socket connected. */
export type RoomLiveAgent = {
  available: boolean
  base?: string
  busy: boolean
  color: string
  kind: RoomSeatKind
  label: string
  name: string
  role: string
}

export type RoomAgentStatusResponse = {
  paused?: boolean
} & Record<string, RoomLiveAgent | boolean | undefined>

export type RoomAgentScope = {
  organizationPublicId?: string
  projectPublicId?: string
  sessionHash?: string
  chatHash?: string
}

type RoomInvocationScope = {
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
  chatHash?: string
}

export type RepositoryActor = {
  actor_id: string
  continuity_status: string
  harnesses: RepositoryActorHarness[]
  label: string
  role: string
  slot: string
}

export type RepositoryActorModel = {
  default: boolean
  label: string
  model_profile_id: string | null
}

export type RepositoryActorHarness = {
  available: boolean
  blocked_code: string | null
  blocked_reason: string | null
  harness_profile_id: string
  label: string
  models: RepositoryActorModel[]
}

export type RoomInvocationSession = {
  active_runtime_binding?: {
    provider: string
    model: string
    variant_id: string | null
    target_fingerprint: string
  } | null
  actor_id: string
  actor_role?: string | null
  actor_slot?: string | null
  created_at?: string | null
  failure_code?: string | null
  failure_detail?: string | null
  harness_profile_id: string
  model_profile_id: string | null
  repository_id: string
  runtime_session_id: string
  started_at?: string | null
  status: 'resolving' | 'launching' | 'reconnecting' | 'online' | 'stopping' | 'stopped' | 'failed' | 'stop_failed'
  stopped_at?: string | null
}

export type RoomInvocationOptionsResponse = {
  actors: RepositoryActor[]
  repository: {
    continuity_status: string
    id: string
    name: string
  }
  runtime_sessions: RoomInvocationSession[]
}

export type RoomInvocationResponse = RoomInvocationSession

export type RoomInvocationStopResponse = RoomInvocationSession

export type RoomInvocationSelection = {
  actor_id: string
  harness_profile_id: string
  model_profile_id: string | null
}

function normalizeKind(raw: unknown): RoomSeatKind {
  const k = typeof raw === 'string' ? raw.trim().toLowerCase() : ''
  if (k === 'cli' || k === 'bridge' || k === 'ack') return k
  return ''
}

/**
 * Parse /api/status into a list of registered room agents.
 * Keys that are not agent objects (e.g. `paused`) are skipped.
 * available === true only while the governed runtime socket is connected.
 */
export function parseRoomLiveAgents(payload: RoomAgentStatusResponse): RoomLiveAgent[] {
  const agents: RoomLiveAgent[] = []
  for (const [name, value] of Object.entries(payload)) {
    if (name === 'paused' || !value || typeof value !== 'object') continue
    const entry = value as Partial<RoomLiveAgent>
    agents.push({
      name,
      available: Boolean(entry.available),
      busy: Boolean(entry.busy),
      label: typeof entry.label === 'string' && entry.label.trim() ? entry.label : name,
      color: typeof entry.color === 'string' && entry.color.trim() ? entry.color : '#888888',
      role: typeof entry.role === 'string' ? entry.role : '',
      kind: normalizeKind(entry.kind),
      base: typeof entry.base === 'string' && entry.base.trim() ? entry.base : undefined,
    })
  }
  return agents.sort((a, b) => a.name.localeCompare(b.name))
}

export function roomAgentStatusPath(scope: RoomAgentScope): string {
  if (!scope.organizationPublicId || !scope.projectPublicId || !scope.sessionHash) {
    throw new Error('organization, project, and session scope are required')
  }
  const params = new URLSearchParams({
    organization_public_id: scope.organizationPublicId,
    project_public_id: scope.projectPublicId,
    session_hash: scope.sessionHash,
  })
  return `/api/status?${params.toString()}`
}

export function roomAgentStatusQueryKey(scope?: RoomAgentScope) {
  return [
    'room-agent-status',
    scope?.organizationPublicId ?? '',
    scope?.projectPublicId ?? '',
    scope?.sessionHash ?? '',
  ] as const
}

export function roomInvocationOptionsPath(scope: RoomInvocationScope): string {
  const params = new URLSearchParams({
    organization_public_id: scope.organizationPublicId,
    project_public_id: scope.projectPublicId,
    session_hash: scope.sessionHash,
  })
  if (scope.chatHash !== undefined) params.set('chat_hash', scope.chatHash)
  return `/api/local-runtime/room-invocation-options?${params.toString()}`
}

export function roomInvocationOptionsQueryKey(scope: RoomAgentScope) {
  const roomKey = [
    'room-invocation-options',
    scope.organizationPublicId ?? '',
    scope.projectPublicId ?? '',
    scope.sessionHash ?? '',
  ] as const
  return scope.chatHash === undefined ? roomKey : [...roomKey, scope.chatHash] as const
}

export async function getRoomInvocationOptions(scope: RoomInvocationScope): Promise<RoomInvocationOptionsResponse> {
  return pdoJson<RoomInvocationOptionsResponse>(roomInvocationOptionsPath(scope))
}

export async function createRoomInvocation(input: RoomInvocationScope & {
  actorId: string
  harnessProfileId: string
  modelProfileId: string | null
}): Promise<RoomInvocationResponse> {
  return pdoJson<RoomInvocationResponse>('/api/local-runtime/room-invocations', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      actor_id: input.actorId,
      harness_profile_id: input.harnessProfileId,
      model_profile_id: input.modelProfileId,
      organization_public_id: input.organizationPublicId,
      project_public_id: input.projectPublicId,
      session_hash: input.sessionHash,
      chat_hash: input.chatHash,
      headless: true,
    }),
  })
}

export async function stopRoomInvocation(input: RoomInvocationScope & {
  runtimeSessionId: string
}): Promise<RoomInvocationStopResponse> {
  return pdoJson<RoomInvocationStopResponse>(
    `/api/local-runtime/room-invocations/${encodeURIComponent(input.runtimeSessionId)}/stop`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        organization_public_id: input.organizationPublicId,
        project_public_id: input.projectPublicId,
        session_hash: input.sessionHash,
        chat_hash: input.chatHash,
      }),
    },
  )
}

export async function getRoomAgentStatus(scope: RoomAgentScope): Promise<RoomLiveAgent[]> {
  const payload = await pdoJson<RoomAgentStatusResponse>(roomAgentStatusPath(scope))
  return parseRoomLiveAgents(payload)
}
