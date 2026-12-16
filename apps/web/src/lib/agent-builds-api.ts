import { useQuery } from '@tanstack/react-query'
import { useAuth } from '@/components/auth/AuthProvider'
import { isLocalPdoRuntime, pdoJson } from '@/lib/pdo-api'

export type AgentScope = { organizationPublicId: string; projectPublicId: string }
export type AgentReceipt = { agent_id: string; revision_id: string }
export type AgentSummary = AgentReceipt & {
  name: string
  label: string
  harness_id: string
  provider: string
  description: string
}
export type AgentRoster = { items: AgentSummary[]; can_manage: boolean }
export type AgentDraft = Omit<AgentSummary, keyof AgentReceipt> & {
  role: 'worker' | 'manager' | 'principal'
  instructions: string
}
export type AgentBuild = AgentDraft & AgentReceipt & {
  schema_version: 1
  organization_public_id: string
  project_public_id: string
  connection_id: null
  model_preference: { mode: 'harness_default' }
  memory: { scope: 'private' }
  resources: Record<'skills' | 'hooks' | 'plugins' | 'knowledge' | 'connectors', []>
}
export type AgentWrite = AgentDraft & {
  operation_id: string
  selection_version: number
  offer_version: number
}

export function hostedAgentPages() {
  return typeof window !== 'undefined' && !isLocalPdoRuntime(window.location.href)
}

function path(scope: AgentScope, agentId?: string) {
  const root = '/api/o/' + encodeURIComponent(scope.organizationPublicId) +
    '/projects/' + encodeURIComponent(scope.projectPublicId) + '/agent-definitions'
  return root + (agentId ? '/' + encodeURIComponent(agentId) + '/build' : '/builds')
}

export const agentBuildsKey = (scope: AgentScope, user?: string) =>
  ['project-agent-builds', user, scope.organizationPublicId, scope.projectPublicId] as const

export function useAgentRoster(scope: AgentScope) {
  const { account } = useAuth()
  return useQuery({
    queryKey: [...agentBuildsKey(scope, account?.user.id), 'roster'],
    queryFn: ({ signal }) => pdoJson<AgentRoster>(path(scope), { signal }),
    enabled: Boolean(account?.user.id),
    refetchOnMount: 'always',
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

export function saveAgentBuild(scope: AgentScope, body: AgentWrite, original?: AgentReceipt) {
  return pdoJson<AgentReceipt>(path(scope, original?.agent_id), {
    method: original ? 'PUT' : 'POST',
    body: JSON.stringify(original ? { ...body, expected_revision: original.revision_id } : body),
  })
}
