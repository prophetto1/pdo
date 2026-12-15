import { keepPreviousData, useQuery } from '@tanstack/react-query'

import {
  listCatalogTargets,
  listProviderCatalog,
  type CatalogQuery,
  type ProviderCapability,
} from '@/lib/organization-ai-api'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'

export function useProviderCatalog({
  organizationPublicId,
  ...filters
}: Omit<CatalogQuery, 'providerId'> & { organizationPublicId: string }) {
  return useQuery({
    queryKey: QUERY_KEYS.organizationAi.providers(organizationPublicId, filters),
    queryFn: () => listProviderCatalog(organizationPublicId, filters),
    enabled: Boolean(organizationPublicId),
    placeholderData: keepPreviousData,
    ...QUERY_POLICY.settings,
  })
}

export function useProviderTargets({
  organizationPublicId,
  ...filters
}: CatalogQuery & {
  capability: ProviderCapability
  organizationPublicId: string
}) {
  return useQuery({
    queryKey: QUERY_KEYS.organizationAi.targets(organizationPublicId, filters),
    queryFn: () => listCatalogTargets(organizationPublicId, filters),
    enabled: Boolean(organizationPublicId && filters.capability),
    placeholderData: keepPreviousData,
    ...QUERY_POLICY.settings,
  })
}
