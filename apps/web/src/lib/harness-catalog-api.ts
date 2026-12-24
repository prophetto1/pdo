import { useQuery } from '@tanstack/react-query'

import { useAuth } from '@/components/auth/AuthProvider'
import { pdoJson } from '@/lib/pdo-api'

export type HarnessChoice = {
  harness_id: string
  title: string
  icon: string
  description: string
  provider_key: string
  provider_label: string
  enabled: boolean
  version: number
  offer_version: number
  setup?: { id: string; model_id: string | null } | null
}

export type HarnessCatalog = {
  scope: 'organization' | 'project'
  can_manage: boolean
  items: HarnessChoice[]
}

function catalogPath(organization: string, project?: string) {
  const root = '/api/o/' + encodeURIComponent(organization)
  return (project ? root + '/projects/' + encodeURIComponent(project) : root) + '/harness-catalog'
}

export const harnessCatalogKey = (organization: string, principal?: string) =>
  ['harness-catalog', organization, principal] as const

export function useHarnessCatalog(organization: string, project?: string) {
  const { account } = useAuth()
  return useQuery({
    queryKey: [...harnessCatalogKey(organization, account?.user.id), project ?? null],
    queryFn: ({ signal }) => pdoJson<HarnessCatalog>(catalogPath(organization, project), { signal }),
    enabled: Boolean(organization && account?.user.id),
    retry: false,
    staleTime: 5 * 60 * 1000,
    gcTime: 30 * 60 * 1000,
    refetchOnWindowFocus: false,
  })
}

export function setHarnessChoice(organization: string, project: string | undefined, item: HarnessChoice, operationId: string) {
  const path = [catalogPath(organization, project), encodeURIComponent(item.harness_id), encodeURIComponent(item.provider_key)]
  return pdoJson<HarnessChoice>(path.join('/'), {
    method: 'PUT',
    body: JSON.stringify({
      enabled: !item.enabled,
      expected_version: item.version,
      operation_id: operationId,
      ...(project ? { offer_version: item.offer_version } : {}),
    }),
  })
}

export type RuntimeSetupSave = {
  operation_id: string
  expected_offer_version: number
  configuration: { model_id: string | null }
}

export type ProjectRuntimeSetupSave = Omit<RuntimeSetupSave, 'configuration'> & {
  expected_selection_version: number
  configuration: RuntimeSetupSave['configuration'] | null
}

export function saveRuntimeSetup(organization: string, project: string | undefined, item: HarnessChoice,
  body: RuntimeSetupSave | ProjectRuntimeSetupSave) {
  const path = [catalogPath(organization, project), encodeURIComponent(item.harness_id),
    encodeURIComponent(item.provider_key), 'setup']
  return pdoJson<HarnessChoice>(path.join('/'), { method: 'PUT', body: JSON.stringify(body) })
}
