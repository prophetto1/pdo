/** A safe snapshot for just the current main chat. Keys never grant access. */
export type GroupParticipant = {
  key: string
  kind: 'person' | 'agent'
  label: string
  role?: 'owner' | 'editor' | 'viewer'
  state?: 'available' | 'offline' | 'draft' | 'ambiguous'
  mention?: string
}

export type GroupChat = {
  ownerKey: string
  selfKey: string
  canPost: boolean
  members: GroupParticipant[]
  unavailable?: boolean
}

function participant(value: unknown): value is GroupParticipant {
  if (value === null || typeof value !== 'object') return false
  const item = value as Record<string, unknown>
  if (typeof item.key !== 'string' || !item.key || typeof item.label !== 'string' || !item.label) return false
  if (item.kind === 'person') {
    return (item.role === 'owner' || item.role === 'editor' || item.role === 'viewer')
      && item.mention === undefined && item.state === undefined
  }
  if (item.kind !== 'agent') return false
  return item.state === 'available'
    ? typeof item.mention === 'string' && /^[\p{L}\p{N}_-]+$/u.test(item.mention)
    : (item.state === 'offline' || item.state === 'draft' || item.state === 'ambiguous') && item.mention === undefined
}

export function readParticipants(items: unknown, selfKey: string): GroupParticipant[] | null {
  if (!Array.isArray(items) || !items.every(participant)) return null
  if (new Set(items.map(item => item.key)).size !== items.length) return null
  if (!items.some(item => item.kind === 'person' && item.key === selfKey)) return null
  return items
}

export function participantTone(member: Pick<GroupParticipant, 'kind' | 'key' | 'label'>): number {
  const input = `${member.kind}:${member.key || member.label}`
  let hash = 2166136261
  for (const character of input) {
    hash ^= character.codePointAt(0) ?? 0
    hash = Math.imul(hash, 16777619)
  }
  return (hash >>> 0) % 8
}
