import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  createProviderConnection,
  deleteProviderConnection,
  listProviderConnections,
  patchProviderConnection,
  replaceProviderCredential,
  revokeProviderCredential,
  startProviderAction,
  type ConnectionQuery,
  type ProviderConnectionActionCreate,
  type ProviderConnectionCreate,
  type ProviderConnectionPatch,
  type ProviderCredentialReplace,
} from '@/lib/organization-ai-api'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'

function useInvalidateOrganizationAi(organizationPublicId: string) {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries({
    queryKey: ['organization-ai', organizationPublicId],
  })
}

export function useProviderConnections({
  organizationPublicId,
  ...filters
}: ConnectionQuery & { organizationPublicId: string }) {
  return useQuery({
    queryKey: QUERY_KEYS.organizationAi.connections(organizationPublicId, filters),
    queryFn: () => listProviderConnections(organizationPublicId, filters),
    enabled: Boolean(organizationPublicId),
    placeholderData: keepPreviousData,
    ...QUERY_POLICY.settings,
  })
}

export function useCreateProviderConnection(organizationPublicId: string) {
  const invalidate = useInvalidateOrganizationAi(organizationPublicId)
  return useMutation({
    mutationFn: (input: ProviderConnectionCreate) =>
      createProviderConnection(organizationPublicId, input),
    onSuccess: invalidate,
  })
}

export function usePatchProviderConnection(organizationPublicId: string) {
  const invalidate = useInvalidateOrganizationAi(organizationPublicId)
  return useMutation({
    mutationFn: ({ input, publicId }: { input: ProviderConnectionPatch; publicId: string }) =>
      patchProviderConnection(organizationPublicId, publicId, input),
    onSuccess: invalidate,
  })
}

export function useReplaceProviderCredential(organizationPublicId: string) {
  const invalidate = useInvalidateOrganizationAi(organizationPublicId)
  return useMutation({
    mutationFn: ({ input, publicId }: { input: ProviderCredentialReplace; publicId: string }) =>
      replaceProviderCredential(organizationPublicId, publicId, input),
    onSuccess: invalidate,
  })
}

export function useRevokeProviderCredential(organizationPublicId: string) {
  const invalidate = useInvalidateOrganizationAi(organizationPublicId)
  return useMutation({
    mutationFn: ({ expectedVersion, publicId }: { expectedVersion: number; publicId: string }) =>
      revokeProviderCredential(organizationPublicId, publicId, expectedVersion),
    onSuccess: invalidate,
  })
}

export function useDeleteProviderConnection(organizationPublicId: string) {
  const invalidate = useInvalidateOrganizationAi(organizationPublicId)
  return useMutation({
    mutationFn: ({ expectedVersion, publicId }: { expectedVersion: number; publicId: string }) =>
      deleteProviderConnection(organizationPublicId, publicId, expectedVersion),
    onSuccess: invalidate,
  })
}

export function useStartProviderAction(organizationPublicId: string) {
  const invalidate = useInvalidateOrganizationAi(organizationPublicId)
  return useMutation({
    mutationFn: ({ input, publicId }: {
      input: ProviderConnectionActionCreate
      publicId: string
    }) => startProviderAction(organizationPublicId, publicId, input),
    onSuccess: invalidate,
  })
}
