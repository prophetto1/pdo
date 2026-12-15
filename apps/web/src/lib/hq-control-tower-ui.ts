/**
 * HQ control-tower UI pure state helpers.
 * Direction: dod/direction/platform/2026-08-04-hq-control-tower-ui.md
 *
 * Friction rule: the system remembers the theater. The user only intervenes when
 * the bind is missing or wrong — never a cold-start ceremony by default.
 */

export type HqRepository = {
  id: string
  label: string
  path: string
}

export type HqHarnessAttachment = {
  profile: string
  label: string
  status: 'online' | 'busy' | 'offline'
  primary?: boolean
}

export type HqActor = {
  actorId: string
  label: string
  role: string
  harnesses: HqHarnessAttachment[]
}

export type HqRecentRoom = {
  id: string
  title: string
  repositoryId: string
  updatedLabel: string
}

export type HqColdStartMode = 'choose-theater' | 'return-to-work'

export type HqDemoState = 'no-repo' | 'return' | 'room'

export type HqControlTowerViewModel = {
  mode: HqColdStartMode
  repository: HqRepository | null
  recentRooms: HqRecentRoom[]
  actors: HqActor[]
  roomTitle: string | null
  stickyTo: string[]
  runtimeDockOpen: boolean
  showRoomStage: boolean
  /** Soft recovery only — never the default product path. */
  emptyTheaterPrompt: string | null
  /** True when repo is ambient status, not a homework assignment. */
  repoIsQuietStatus: boolean
  /** Prefer auto-resume last/first recent room when returning to work. */
  preferredRoomId: string | null
}

/** Demo catalogs used by the design surface (and tests). */
export const HQ_DEMO_REPOSITORIES: HqRepository[] = [
  { id: 'jwc', label: 'JWC', path: 'C:\\Work\\jwc' },
  { id: 'lia', label: 'LIA', path: 'C:\\Work\\lia' },
]

/** Simulated last-used theater for auto-bind demos. */
export const HQ_DEMO_LAST_REPOSITORY_ID = 'jwc'

export const HQ_DEMO_RECENT_ROOMS: HqRecentRoom[] = [
  {
    id: 'room-plan-slice',
    title: 'Plan slice — rail + Call',
    repositoryId: 'jwc',
    updatedLabel: '12m ago',
  },
  {
    id: 'room-identity',
    title: 'Actor ≠ harness review',
    repositoryId: 'jwc',
    updatedLabel: '1h ago',
  },
  {
    id: 'room-lia-ops',
    title: 'LIA ops standup',
    repositoryId: 'lia',
    updatedLabel: 'Yesterday',
  },
]

export const HQ_DEMO_ACTORS: HqActor[] = [
  {
    actorId: 'agent-general-01',
    label: 'General',
    role: 'worker',
    harnesses: [
      { profile: 'codex', label: 'Codex', status: 'online', primary: true },
      { profile: 'grok-build', label: 'Grok Build', status: 'offline' },
    ],
  },
  {
    actorId: 'agent-maintainer-01',
    label: 'Maintainer',
    role: 'manager',
    harnesses: [
      { profile: 'codex', label: 'Codex', status: 'busy', primary: true },
    ],
  },
  {
    actorId: 'agent-principal-01',
    label: 'Principal',
    role: 'principal',
    harnesses: [
      { profile: 'grok-build', label: 'Grok Build', status: 'offline', primary: true },
    ],
  },
]

/**
 * Auto-bind theater: last known id if still in catalog, else first catalog entry.
 * Never force a picker when something valid can be assumed.
 */
export function resolveLastRepository(
  lastRepositoryId: string | null | undefined,
  catalog: HqRepository[],
): HqRepository | null {
  if (!catalog.length) return null
  const wanted = (lastRepositoryId ?? '').trim()
  if (wanted) {
    const hit = catalog.find((r) => r.id === wanted)
    if (hit) return hit
  }
  return catalog[0] ?? null
}

/**
 * Dual cold-start: choose-theater only when no bind is possible.
 * Valid repository (including auto-bind) → return-to-work.
 */
export function resolveColdStartMode(
  repository: HqRepository | null | undefined,
): HqColdStartMode {
  if (!repository || !repository.id.trim()) {
    return 'choose-theater'
  }
  return 'return-to-work'
}

/** Recent rooms filtered to the selected repository (no cross-repo bleed). */
export function recentRoomsForRepository(
  rooms: HqRecentRoom[],
  repositoryId: string | null | undefined,
): HqRecentRoom[] {
  if (!repositoryId) return []
  return rooms.filter((room) => room.repositoryId === repositoryId)
}

/** Prefer last room id if still in list; else first recent. */
export function preferredRecentRoomId(
  rooms: HqRecentRoom[],
  lastRoomId?: string | null,
): string | null {
  if (rooms.length === 0) return null
  const wanted = (lastRoomId ?? '').trim()
  if (wanted && rooms.some((r) => r.id === wanted)) return wanted
  return rooms[0]?.id ?? null
}

/**
 * People rows must be actors. Harnesses are secondary attachments only.
 * Rejects peer-only CLI-brand person rows (e.g. sole label "Grok" / "Codex").
 */
export function isActorPersonRow(row: {
  label: string
  harnesses?: HqHarnessAttachment[]
}): boolean {
  const brandOnly = /^(grok|claude|codex|gemini|kimi|qwen)$/i
  if (brandOnly.test(row.label.trim())) {
    return false
  }
  return Array.isArray(row.harnesses)
}

/** Primary harness under an actor, if any. */
export function primaryHarness(
  actor: HqActor,
): HqHarnessAttachment | undefined {
  return (
    actor.harnesses.find((h) => h.primary) ??
    actor.harnesses.find((h) => h.status === 'online') ??
    actor.harnesses[0]
  )
}

/** Composer scope chips: Repo · Room · To: */
export function composerScopeChips(input: {
  repositoryLabel: string | null
  roomTitle: string | null
  stickyTo: string[]
}): { repo: string; room: string; to: string } {
  return {
    repo: input.repositoryLabel?.trim() || 'No repository',
    room: input.roomTitle?.trim() || 'No room',
    to:
      input.stickyTo.length > 0
        ? input.stickyTo.map((n) => (n.startsWith('@') ? n : `@${n}`)).join(' ')
        : 'Anyone',
  }
}

export function parseDemoState(raw: string | null | undefined): HqDemoState {
  const value = (raw ?? '').trim().toLowerCase()
  if (value === 'no-repo' || value === 'choose' || value === 'choose-theater') {
    return 'no-repo'
  }
  if (value === 'return' || value === 'return-to-work') {
    return 'return'
  }
  if (value === 'room' || value === 'populated') {
    return 'room'
  }
  // Default open = resume (not choose-theater ceremony).
  return 'return'
}

/**
 * Build the full control-tower view model for a demo state.
 * Shipped entry for the design surface and unit tests.
 */
export function buildControlTowerViewModel(
  state: HqDemoState,
  options?: {
    runtimeDockOpen?: boolean
    lastRepositoryId?: string | null
    lastRoomId?: string | null
  },
): HqControlTowerViewModel {
  const runtimeDockOpen = options?.runtimeDockOpen ?? state === 'room'
  const lastRepositoryId =
    options?.lastRepositoryId === undefined
      ? HQ_DEMO_LAST_REPOSITORY_ID
      : options.lastRepositoryId

  // Rare recovery: no bind possible (empty catalog / explicit no-repo demo).
  if (state === 'no-repo') {
    return {
      mode: 'choose-theater',
      repository: null,
      recentRooms: [],
      actors: [],
      roomTitle: null,
      stickyTo: [],
      runtimeDockOpen: false,
      showRoomStage: false,
      emptyTheaterPrompt:
        'No theater bound yet — pick one when you’re ready (only needed once).',
      repoIsQuietStatus: false,
      preferredRoomId: null,
    }
  }

  const repository = resolveLastRepository(
    lastRepositoryId,
    HQ_DEMO_REPOSITORIES,
  )
  if (!repository) {
    return buildControlTowerViewModel('no-repo', options)
  }

  const recentRooms = recentRoomsForRepository(
    HQ_DEMO_RECENT_ROOMS,
    repository.id,
  )
  const preferredRoomId = preferredRecentRoomId(
    recentRooms,
    options?.lastRoomId,
  )
  const preferredRoom =
    recentRooms.find((r) => r.id === preferredRoomId) ?? recentRooms[0] ?? null

  // Return-to-work: auto-bind repo and land on preferred room when possible
  // so the human does not pick theater then pick room as two chores.
  if (state === 'return') {
    const canResumeRoom = Boolean(preferredRoom)
    return {
      mode: 'return-to-work',
      repository,
      recentRooms,
      actors: canResumeRoom
        ? HQ_DEMO_ACTORS
        : HQ_DEMO_ACTORS.map((a) => ({
            ...a,
            harnesses: a.harnesses.map((h) => ({
              ...h,
              status: 'offline' as const,
            })),
          })),
      roomTitle: preferredRoom?.title ?? null,
      stickyTo: canResumeRoom ? ['General'] : [],
      runtimeDockOpen: canResumeRoom ? runtimeDockOpen : false,
      showRoomStage: canResumeRoom,
      emptyTheaterPrompt: null,
      repoIsQuietStatus: true,
      preferredRoomId,
    }
  }

  // Explicit populated room demo
  return {
    mode: 'return-to-work',
    repository,
    recentRooms,
    actors: HQ_DEMO_ACTORS,
    roomTitle: preferredRoom?.title ?? 'Construction room',
    stickyTo: ['General'],
    runtimeDockOpen,
    showRoomStage: true,
    emptyTheaterPrompt: null,
    repoIsQuietStatus: true,
    preferredRoomId,
  }
}
