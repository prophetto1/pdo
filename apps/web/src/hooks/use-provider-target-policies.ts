import { useMutation, useQueryClient } from '@tanstack/react-query'

import {
  setProviderTargetPolicy,
  type CatalogTargetPolicyUpdate,
} from '@/lib/organization-ai-api'

export function useSetProviderTargetPolicy(organizationPublicId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (input: CatalogTargetPolicyUpdate) =>
      setProviderTargetPolicy(organizationPublicId, input),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: ['organization-ai', organizationPublicId, 'targets'],
        }),
        queryClient.invalidateQueries({
          queryKey: ['organization-ai', organizationPublicId, 'service-roles'],
        }),
        queryClient.invalidateQueries({
          queryKey: ['agent-capabilities', organizationPublicId],
        }),
      ])
    },
  })
}
