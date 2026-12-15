import { PdoApiError, pdoJson } from '@/lib/pdo-api'
import {
  executionOptionsSearch, loadExecutionOptionPages,
  type ExecutionOptionsPage, type ExecutionOptionsRequest, type ExecutionScope,
} from './agent-execution-option-state'

export type { ExecutionBinding, ExecutionOption, ExecutionOptionsPage, ExecutionOptionsRequest, ExecutionScope } from './agent-execution-option-state'

export type SetupMarketplaceMetadata = {
  label: string
  description: string
  vendor: string
  homepage: string
  tags: string[]
  featured: boolean
  order: number
  icon: string
  binary: string | null
  dependencies: string[]
  platforms: string[]
  support: string[]
}

export type SetupPreset = {
  id: string
  title: string
  subtitle: string
  group: 'vendor' | 'choose_provider'
  lifecycle: 'current' | 'legacy' | 'retired'
  search_aliases: string[]
  provider_ids: string[]
  auth_modes: ('native_account' | 'organization_api' | 'organization_subscription')[]
  runtime_label: string
  state: 'support_pending' | 'install_required' | 'connect_account' | 'choose_model' | 'detected'
  reason_code: string | null
  marketplace?: SetupMarketplaceMetadata | null
}

export type SetupPresets = {
  version: 1
  enabled: boolean
  revision: string
  can_manage_connections: boolean
  host: {
    kind: 'local_windows'
    enrollment: 'connected' | 'unbound' | 'waiting' | 'offline' | 'stale' | 'unknown'
    attachment?: 'attached' | 'required' | 'unknown'
  }
  items: SetupPreset[]
}

export async function getSetupPresets(scope: ExecutionScope, signal?: AbortSignal): Promise<SetupPresets | null> {
  try {
    return await pdoJson<SetupPresets>(
      `/api/o/${encodeURIComponent(scope.organizationPublicId)}/projects/${encodeURIComponent(scope.projectPublicId)}/agent-definitions/setup-presets`,
      { signal, cache: 'no-store' },
    )
  } catch (error) {
    // Older API processes can serve the existing builder without this optional route.
    if (error instanceof PdoApiError && error.status === 404 && !error.code && error.message === 'Not Found') {
      return null
    }
    throw error
  }
}

export type CodexSetupAccount = {
  state: 'authenticated' | 'sign_in_required' | 'install_required' | 'unavailable'
  sign_in: {
    id: string
    state: 'starting' | 'waiting' | 'completed' | 'failed' | 'cancelled'
    verification_url: string | null
    user_code: string | null
  } | null
}

function codexSetupPath(scope: ExecutionScope) {
  return `/api/o/${encodeURIComponent(scope.organizationPublicId)}/projects/${encodeURIComponent(scope.projectPublicId)}/agent-definitions/setup-presets/codex`
}

export function codexSetupAccountKey(scope: ExecutionScope) {
  return ['codex-setup-account', scope.viewerId, scope.organizationPublicId, scope.projectPublicId] as const
}

export function getCodexSetupAccount(scope: ExecutionScope, signal?: AbortSignal) {
  return pdoJson<CodexSetupAccount>(`${codexSetupPath(scope)}/account`, { signal })
}

export function startCodexSetupSignIn(scope: ExecutionScope, method: 'browser' | 'device_code') {
  return pdoJson<CodexSetupAccount>(`${codexSetupPath(scope)}/sign-in`, {
    method: 'POST', body: JSON.stringify({ method }),
  })
}

export function cancelCodexSetupSignIn(scope: ExecutionScope, attemptId: string) {
  return pdoJson<CodexSetupAccount>(`${codexSetupPath(scope)}/sign-in/${encodeURIComponent(attemptId)}`, { method: 'DELETE' })
}

export function getAgentExecutionOptions(
  scope: ExecutionScope, request: ExecutionOptionsRequest, { signal }: { signal?: AbortSignal } = {},
) {
  return pdoJson<ExecutionOptionsPage>(
    `/api/o/${encodeURIComponent(scope.organizationPublicId)}/projects/${encodeURIComponent(scope.projectPublicId)}/agent-definitions/execution-options?${executionOptionsSearch(request)}`,
    { signal },
  )
}

export function loadAgentExecutionOptions(
  scope: ExecutionScope, request: ExecutionOptionsRequest, { signal }: { signal?: AbortSignal } = {},
) {
  return loadExecutionOptionPages(async (cursor) => {
    const page = await getAgentExecutionOptions(scope, { ...request, cursor }, { signal })
    if (page.purpose !== request.purpose) throw new Error('Execution option purpose changed. Retry options.')
    return page
  }, signal)
}

export type AgentCapabilityAvailability = {
  id: string
  label: string
  available: boolean
  unavailable_reason: string | null
  reason_codes: string[]
}

export type AgentCapabilityProvider = AgentCapabilityAvailability

export type AgentCapabilityConnection = AgentCapabilityAvailability & {
  provider_id: string
  kind: 'subscription' | 'api' | 'subscription_runtime' | 'gateway' | 'local_runtime'
}

export type AgentCapabilityModel = AgentCapabilityAvailability & {
  provider_ids: string[]
  variants: string[]
}

export type AgentCapabilityHarness = AgentCapabilityModel & {
  connection_kinds: Array<AgentCapabilityConnection['kind']>
  capabilities: Readonly<Record<string, boolean>> | null
}

export type AgentCapabilityCatalog = {
  catalog_version: number
  catalog_composition_revision: string | null
  providers: AgentCapabilityProvider[]
  connections: AgentCapabilityConnection[]
  models: AgentCapabilityModel[]
  harnesses: AgentCapabilityHarness[]
  truncated: boolean
  deprecation?: {
    deprecated: boolean
    replacement_paths: string[]
  }
}

export function agentCapabilitiesQueryKey(
  organizationPublicId: string,
  projectPublicId: string,
) {
  return [
    'agent-capabilities',
    organizationPublicId,
    projectPublicId,
  ] as const
}

export function getAgentCapabilities(
  organizationPublicId: string,
  projectPublicId: string,
) {
  return pdoJson<AgentCapabilityCatalog>(
    `/api/o/${encodeURIComponent(organizationPublicId)}/projects/${encodeURIComponent(
      projectPublicId,
    )}/agent-definitions/capabilities`,
  )
}
