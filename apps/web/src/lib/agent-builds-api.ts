import { useQuery } from '@tanstack/react-query'
import { useAuth } from '@/components/auth/AuthProvider'
import { pdoJson } from '@/lib/pdo-api'
import { QUERY_POLICY } from '@/lib/query-policy'

export type AgentScope = { organizationPublicId: string; projectPublicId: string }
export type AgentReceipt = { agent_id: string; revision_id: string }
export type AgentSummary = AgentReceipt & {
  name: string
  label: string
  harness_id: string
  provider: string
  description: string
}
// Drafts have no execution authority. Selection for a run requires explicit publication.
type AgentRosterEntry = AgentSummary & {
  lifecycle_state?: 'draft' | 'published' | 'archived'
  voice_profile_public_id?: string | null
}
export type AgentRoster = { items: AgentRosterEntry[]; can_manage: boolean }
export type AgentProfileDraft = Omit<AgentSummary, keyof AgentReceipt | 'harness_id' | 'provider'> & {
  role: 'worker' | 'manager' | 'principal'
  instructions: string
}
export type AgentDraft = AgentProfileDraft & Pick<AgentSummary, 'harness_id' | 'provider'>
type AgentBuildBase = AgentDraft & AgentReceipt & {
  organization_public_id: string
  project_public_id: string
  connection_id: null
  memory: { scope: 'private' }
  resources: Record<'skills' | 'hooks' | 'knowledge' | 'plugins' | 'connectors', []>
}
export type AgentBuild = AgentBuildBase & (
  { schema_version: 1; model_preference: { mode: 'harness_default' } } |
  {
    schema_version: 2
    runtime_setup: {
      setup_id: string
      offer_version: number
      selection_version: number
      update_policy: 'pinned'
    }
    model_preference: { mode: 'harness_default' } | { mode: 'explicit'; model_id: string }
  }
)
type AgentSetupWrite = AgentDraft & {
  operation_id: string
  selection_version: number
  offer_version: number
  expected_setup_id?: string
}
export type AgentWrite = AgentSetupWrite | (AgentSetupWrite & {
  setup_action: 'change'
  expected_revision: string
}) | (AgentProfileDraft & {
  operation_id: string
  setup_action: 'preserve'
  expected_revision: string
})

export function savedAgentModel(agent: AgentBuild) {
  if (agent.schema_version === 1) return 'Model not recorded'
  return agent.model_preference.mode === 'explicit' ? agent.model_preference.model_id : 'Harness default'
}

function path(scope: AgentScope, agentId?: string) {
  const root = '/api/o/' + encodeURIComponent(scope.organizationPublicId) +
    '/projects/' + encodeURIComponent(scope.projectPublicId) + '/agent-definitions'
  return root + (agentId ? '/' + encodeURIComponent(agentId) + '/build' : '/builds')
}

export const agentBuildsKey = (scope: AgentScope, user?: string) =>
  ['project-agent-builds', user, scope.organizationPublicId, scope.projectPublicId] as const

export function useAgentRoster(scope: AgentScope, enabled = true) {
  const { account } = useAuth()
  return useQuery({
    queryKey: [...agentBuildsKey(scope, account?.user.id), 'roster'],
    queryFn: ({ signal }) => pdoJson<AgentRoster>(path(scope), { signal }),
    enabled: enabled && Boolean(account?.user.id && scope.organizationPublicId && scope.projectPublicId),
    ...QUERY_POLICY.default,
    retry: false,
  })
}

export function useAgentBuild(scope: AgentScope, agentId: string) {
  const { account } = useAuth()
  return useQuery({
    queryKey: [...agentBuildsKey(scope, account?.user.id), 'build', agentId],
    queryFn: ({ signal }) => pdoJson<AgentBuild>(path(scope, agentId), { signal }),
    enabled: Boolean(account?.user.id && agentId),
    refetchOnMount: 'always',
    retry: false,
    gcTime: 0,
  })
}

export function saveAgentBuild(scope: AgentScope, body: AgentWrite, agentId?: string) {
  return pdoJson<AgentReceipt>(path(scope, agentId), {
    method: agentId ? 'PUT' : 'POST',
    body: JSON.stringify(body),
  })
}
