import { pdoJson } from '@/lib/pdo-api'
import type { LibraryScope } from '@/lib/library-route-state'
import type { ContactRecord } from './local-runtime-status'

export type RuntimeBinding = ContactRecord & {
  binding_id: string
  installation_id: string
  machine_label: string
  runtime_version: string
  capabilities: string[]
  created_at: string
}

export type RuntimeGrant = {
  enrollment_id: string
  enrollment_secret: string
  expires_at: string
  grpc_target?: string
  protocol_version?: 1
  runtime_base_url?: string
  runtime_protocol_version?: 2
}

type Inventory = {
  items: RuntimeBinding[]
  can_manage: boolean
  enrollment_available: boolean
  allow_insecure_loopback: boolean
  observed_at: string
  stale_after_seconds: number
}

function runtimeBase({ organizationPublicId, projectPublicId }: LibraryScope) {
  return `/api/organizations/${encodeURIComponent(organizationPublicId)}/projects/${encodeURIComponent(projectPublicId)}`
}

export async function listRuntimeBindings(scope: LibraryScope, signal: AbortSignal) {
  const inventory = await pdoJson<Inventory>(`${runtimeBase(scope)}/local-runtime-bindings`, { signal })
  // A web release can briefly reach an older API during a rollout.
  if (!Array.isArray(inventory?.items) || typeof inventory.can_manage !== 'boolean'
    || typeof inventory.enrollment_available !== 'boolean' || typeof inventory.allow_insecure_loopback !== 'boolean'
    || !Number.isFinite(Date.parse(inventory.observed_at)) || !(inventory.stale_after_seconds > 0)) {
    throw new Error('Computer status is unavailable from this PDO API.')
  }
  // Anchor contact age to the server clock even when the laptop clock is inaccurate.
  return { ...inventory, receivedAt: performance.now() }
}

export function createRuntimeGrant(scope: LibraryScope, signal: AbortSignal) {
  return pdoJson<RuntimeGrant>(`${runtimeBase(scope)}/local-runtime-enrollments`, { method: 'POST', signal })
}

export function revokeRuntimeBinding(scope: LibraryScope, bindingId: string) {
  return pdoJson<RuntimeBinding>(`${runtimeBase(scope)}/local-runtime-bindings/${encodeURIComponent(bindingId)}`, {
    method: 'DELETE',
    body: JSON.stringify({ reason: 'owner_revoked' }),
  })
}
