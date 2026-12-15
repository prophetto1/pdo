import { useQuery } from '@tanstack/react-query'

import { useAuth } from '@/components/auth/AuthProvider'
import { agentCapabilitiesQueryKey, getAgentCapabilities } from '@/lib/agent-capabilities-api'
import { PdoApiError } from '@/lib/pdo-api'
import { listProjects } from '@/lib/projects-client'
import { QUERY_KEYS } from '@/lib/query-policy'
import { canonicalOrganizationPublicId, canonicalProjectPublicId } from '@/lib/route-segments'

export type AiSettingsReadState = 'pending' | 'denied' | 'unavailable' | 'ready'
export type AiSettingsProject =
  | { state: Exclude<AiSettingsReadState, 'ready'> | 'unselected' }
  | { state: 'ready'; publicId: string; name: string }

export const settingsStateLabel = {
  unselected: 'No project selected',
  pending: 'Checking access',
  denied: 'Access denied',
  unavailable: 'Unavailable',
} as const

type ReadQuery = {
  error: unknown
  isFetching: boolean
  isPending: boolean
  fetchStatus: string
}

export function settingsReadState(query: ReadQuery): AiSettingsReadState {
  if (query.error instanceof PdoApiError && [401, 403, 404].includes(query.error.status)) return 'denied'
  if (query.error || query.fetchStatus === 'paused') return 'unavailable'
  if (query.isPending || query.isFetching) return 'pending'
  return 'ready'
}

/** The route identifies the requested project. Its signed-in membership supplies the authoritative ID and name. */
export function useAiSettingsProject(organizationId: string | undefined, projectId: string | undefined, invalid = false) {
  const { account, isAuthenticated } = useAuth()
  const accountOrg = account?.organization?.public_id
  const principal = isAuthenticated ? account?.user.id : null
  const sameOrganization = Boolean(accountOrg && organizationId && canonicalOrganizationPublicId(accountOrg) === canonicalOrganizationPublicId(organizationId))
  const projects = useQuery({
    queryKey: [...QUERY_KEYS.organization.projects(accountOrg), 'ai-settings-membership', principal, projectId],
    queryFn: () => listProjects(accountOrg!),
    enabled: Boolean(principal && projectId && sameOrganization && !invalid),
    retry: false,
    refetchOnMount: 'always',
  })
  let project: AiSettingsProject
  if (invalid || (projectId && accountOrg && !sameOrganization)) {
    project = { state: 'denied' }
  } else if (!projectId) {
    project = { state: 'unselected' }
  } else if (!principal || !sameOrganization) {
    project = { state: 'pending' }
  } else {
    const state = settingsReadState(projects)
    if (state !== 'ready') project = { state }
    else {
      const member = projects.data?.items.find((item) =>
        item.membership_role && canonicalProjectPublicId(item.project_id) === canonicalProjectPublicId(projectId))
      project = member ? { state: 'ready', publicId: member.project_id, name: member.name } : { state: 'denied' }
    }
  }
  return { project, retryProject: projects.refetch }
}

export function useAiSettingsCapabilities(organizationId: string, project: AiSettingsProject) {
  const { account } = useAuth()
  const publicId = project.state === 'ready' ? project.publicId : null
  const query = useQuery({
    queryKey: [...agentCapabilitiesQueryKey(organizationId, publicId ?? ''), account?.user.id],
    queryFn: () => getAgentCapabilities(organizationId, publicId!),
    enabled: Boolean(account?.user.id && publicId),
    retry: false,
    refetchOnMount: 'always',
  })
  return { query, state: project.state === 'ready' ? settingsReadState(query) : project.state }
}
