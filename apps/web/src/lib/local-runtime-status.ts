export type ContactRecord = {
  status: 'active' | 'revoked'
  last_connected_at: string | null
  last_seen_at: string | null
  last_disconnected_at: string | null
}

export type ContactState = 'recent' | 'waiting' | 'offline' | 'stale' | 'revoked'
export type RuntimeStatus = ContactState | 'unpaired' | 'unavailable' | 'checking' | 'unknown'

export const runtimeStatusLabel: Record<RuntimeStatus, string> = {
  recent: 'Recent contact',
  waiting: 'Awaiting first connection',
  offline: 'Disconnected',
  stale: 'No recent contact',
  revoked: 'Access revoked',
  unpaired: 'No computer paired',
  unavailable: 'Setup unavailable',
  checking: 'Checking',
  unknown: 'Status unavailable',
}

export function bindingContact(binding: ContactRecord, now: number, staleAfterSeconds: number): ContactState {
  if (binding.status === 'revoked') return 'revoked'
  if (!binding.last_connected_at) return 'waiting'
  const connected = Date.parse(binding.last_connected_at)
  if (binding.last_disconnected_at && Date.parse(binding.last_disconnected_at) >= connected) return 'offline'
  const contact = Math.max(connected, binding.last_seen_at ? Date.parse(binding.last_seen_at) : connected)
  return now >= contact && now - contact < staleAfterSeconds * 1000 ? 'recent' : 'stale'
}

export function inventoryStatus(states: ContactState[], enrollmentAvailable: boolean): RuntimeStatus {
  for (const state of ['recent', 'waiting', 'stale', 'offline'] as const) {
    if (states.includes(state)) return state
  }
  return enrollmentAvailable ? 'unpaired' : 'unavailable'
}
