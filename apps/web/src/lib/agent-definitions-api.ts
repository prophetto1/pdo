import { pdoJson } from '@/lib/pdo-api'
import type { PilotPresetId } from './agent-execution-option-state'

export type AgentHarnessId =
  | 'direct'
  | 'codex-native'
  | 'codex'
  | 'grok-build'
  | 'openclaw'
  | 'deepseek-harness'

type AgentRuntimeHarnessId = AgentHarnessId | 'provider-chat'

export type AgentRuntimeBindingUpdateRequest = {
  expected_manifest_sha256: string
  provider: string
  connection_id: string
  model: string
  variant_id?: string | null
  harness_id: string
} & ({ execution_option_id: string; expected_execution_revision: string }
  | { execution_option_id?: never; expected_execution_revision?: never })

export type AgentRuntimeBindingUpdateResponse = AgentDefinition & {
  effective_on_next_launch: true
}

export type AgentRuntimeBindingCandidate = {
  candidate_id: string
  label: string
  provider: string
  connection_id: string
  connection_kind: 'api' | 'subscription_runtime' | 'gateway' | 'local_runtime'
  model: string
  variant_id?: string | null
  harness_id: AgentRuntimeHarnessId
  adapter_id: string
  runtime_revision: string
}

type AgentRuntimeBindingCandidateListResponse = {
  catalog_composition_revision: string
  items: AgentRuntimeBindingCandidate[]
}

export type AgentDefinition = {
  id: string
  organization_public_id: string
  project_id: string
  public_id: string
  name: string
  label: string
  description: string
  role: 'worker' | 'manager' | 'principal' | string
  agent_type: string
  permissions: string[]
  capabilities: string[]
  tools: string[]
  skills: string[]
  restrictions: string[]
  provider: string
  connection_id: string
  connection_kind: 'subscription' | 'api' | 'legacy' | string
  model: string
  variant_id?: string | null
  harness_id: string
  voice_profile_public_id?: string | null
  personal_memory_backend?: string
  lifecycle_state: 'draft' | 'published' | 'archived' | string
  created_at: number
  updated_at: number
  manifest_sha256: string
}

export type AgentDefinitionCreateInput = {
  execution_option_id: string
  expected_execution_revision: string
  organization_public_id: string
  project_public_id: string
  name: string
  label?: string
  role?: 'worker' | 'manager' | 'principal'
  provider: string
  connection_id: string
  model: string
  variant_id?: string | null
  harness_id: string
  voice_profile_public_id?: string | null
  instruction?: string
  description?: string
  setup_preset_id?: PilotPresetId
}

// Sensitive instructions are deliberately absent from AgentDefinition/list.
export type AgentProfile = AgentDefinition & {
  instruction: string | null
  access: { can_read_instructions: boolean; can_update_runtime: boolean }
}

function projectAgentDefinitionsPath(
  organizationPublicId: string,
  projectPublicId: string,
  suffix = '',
) {
  return `/api/o/${encodeURIComponent(organizationPublicId)}/projects/${encodeURIComponent(
    projectPublicId,
  )}/agent-definitions${suffix}`
}

export function listAgentDefinitions(
  organizationPublicId: string,
  projectPublicId: string,
) {
  return pdoJson<{ items: AgentDefinition[] }>(
    projectAgentDefinitionsPath(organizationPublicId, projectPublicId),
  )
}

export async function getAgentProfile(
  organizationPublicId: string,
  projectPublicId: string,
  agentPublicId: string,
  signal?: AbortSignal,
): Promise<AgentProfile> {
  const profile = await pdoJson<AgentProfile>(projectAgentDefinitionsPath(
    organizationPublicId, projectPublicId, `/${encodeURIComponent(agentPublicId)}/profile`,
  ), { signal, cache: 'no-store' })
  if (profile.organization_public_id !== organizationPublicId || profile.project_id !== projectPublicId
    || profile.public_id !== agentPublicId || profile.id !== agentPublicId) {
    throw new Error('The agent profile does not match this project and agent.')
  }
  return profile
}

export function createAgentDefinition(input: AgentDefinitionCreateInput) {
  return pdoJson<AgentDefinition>(projectAgentDefinitionsPath(
    input.organization_public_id,
    input.project_public_id,
  ), {
    method: 'POST',
    body: JSON.stringify({
      name: input.name,
      label: input.label,
      role: input.role ?? 'worker',
      provider: input.provider,
      connection_id: input.connection_id,
      model: input.model,
      variant_id: input.variant_id ?? null,
      harness_id: input.harness_id,
      execution_option_id: input.execution_option_id,
      expected_execution_revision: input.expected_execution_revision,
      voice_profile_public_id: input.voice_profile_public_id ?? null,
      instruction: input.instruction,
      description: input.description,
      setup_preset_id: input.setup_preset_id,
    }),
  })
}

export function publishAgentDefinition(
  publicId: string,
  organizationPublicId: string,
  projectPublicId: string,
) {
  return pdoJson<AgentDefinition>(
    projectAgentDefinitionsPath(
      organizationPublicId,
      projectPublicId,
      `/${encodeURIComponent(publicId)}/publish`,
    ),
    { method: 'POST', body: '{}' },
  )
}

export function updateAgentRuntimeBinding(
  organizationPublicId: string,
  projectPublicId: string,
  agentPublicId: string,
  input: AgentRuntimeBindingUpdateRequest,
) {
  return pdoJson<AgentRuntimeBindingUpdateResponse>(
    projectAgentDefinitionsPath(
      organizationPublicId,
      projectPublicId,
      `/${encodeURIComponent(agentPublicId)}/runtime-binding`,
    ),
    { method: 'PATCH', body: JSON.stringify({
      expected_manifest_sha256: input.expected_manifest_sha256,
      provider: input.provider, connection_id: input.connection_id, model: input.model,
      variant_id: input.variant_id ?? null, harness_id: input.harness_id,
      execution_option_id: input.execution_option_id,
      expected_execution_revision: input.expected_execution_revision,
    }) },
  )
}

export function listAgentRuntimeBindingCandidates(
  organizationPublicId: string,
  projectPublicId: string,
) {
  return pdoJson<AgentRuntimeBindingCandidateListResponse>(
    projectAgentDefinitionsPath(
      organizationPublicId,
      projectPublicId,
      '/runtime-binding-candidates',
    ),
  )
}
