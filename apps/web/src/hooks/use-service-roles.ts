import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  assignServiceRole,
  clearServiceRole,
  listServiceRoles,
  type ServiceRoleAssignmentUpdate,
} from '@/lib/organization-ai-api'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'

export function useServiceRoles(organizationPublicId: string) {
  return useQuery({
    queryKey: QUERY_KEYS.organizationAi.serviceRoles(organizationPublicId),
    queryFn: () => listServiceRoles(organizationPublicId),
    enabled: Boolean(organizationPublicId),
    ...QUERY_POLICY.settings,
  })
}

export function useAssignServiceRole(organizationPublicId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ input, roleId }: { input: ServiceRoleAssignmentUpdate; roleId: string }) =>
      assignServiceRole(organizationPublicId, roleId, input),
    onSuccess: () => queryClient.invalidateQueries({
      queryKey: QUERY_KEYS.organizationAi.serviceRoles(organizationPublicId),
    }),
  })
}

export function useClearServiceRole(organizationPublicId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ expectedVersion, roleId }: { expectedVersion: number; roleId: string }) =>
      clearServiceRole(organizationPublicId, roleId, expectedVersion),
    onSuccess: () => queryClient.invalidateQueries({
      queryKey: QUERY_KEYS.organizationAi.serviceRoles(organizationPublicId),
    }),
  })
}
