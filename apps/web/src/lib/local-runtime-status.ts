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

export const projectComputersStatusLabel: Record<RuntimeStatus, string> = {
  ...runtimeStatusLabel,
  recent: 'Seen recently',
  waiting: 'Waiting for first connection',
  unavailable: 'Pairing unavailable',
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


export type RuntimePairingGrantShape = {
  grpc_target?: string
  protocol_version?: 1
  runtime_base_url?: string
  runtime_protocol_version?: 2
}

function shellQuote(value: string) {
  return `'${value.replaceAll("'", "''")}'`
}

function isLoopbackGrpcTarget(target: string) {
  return /^(?:127(?:\.\d{1,3}){3}|localhost|\[::1\]):\d+$/i.test(target)
}

export function runtimePairingCommands(grant: RuntimePairingGrantShape, allowInsecureLoopback: boolean) {
  const rest = grant.runtime_base_url && grant.runtime_protocol_version === 2
  const grpc = grant.grpc_target && grant.protocol_version === 1
  const loopbackRest = rest && /^http:\/\/(?:127(?:\.\d{1,3}){3}|localhost|\[::1\])(?::\d+)?(?:\/|$)/i.test(grant.runtime_base_url!)
  const loopbackGrpc = grpc && isLoopbackGrpcTarget(grant.grpc_target!)
  return {
    primary: rest
      ? `pdo-local-runtime pair --base-url ${shellQuote(grant.runtime_base_url!)}${loopbackRest && allowInsecureLoopback ? ' --allow-insecure-loopback' : ''}`
      : grpc
        ? `pdo-local-runtime enroll --target ${shellQuote(grant.grpc_target!)}${loopbackGrpc && allowInsecureLoopback ? ' --allow-insecure-loopback' : ''}`
        : null,
    legacy: rest && grpc
      ? `pdo-local-runtime enroll --target ${shellQuote(grant.grpc_target!)}${loopbackGrpc && allowInsecureLoopback ? ' --allow-insecure-loopback' : ''}`
      : null,
    mode: rest && grpc ? 'mixed' : rest ? 'rest' : grpc ? 'grpc' : 'none',
  } as const
}
