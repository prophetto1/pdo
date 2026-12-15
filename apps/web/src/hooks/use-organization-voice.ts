import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  createVoiceProfile,
  deleteVoiceProfile,
  getOrganizationVoiceCatalog,
  listVoiceProfiles,
  patchVoiceProfile,
  setDefaultVoiceProfile,
  verifyVoiceProfile,
  type VoiceCatalogCapability,
  type VoiceDefaultUpdateRequest,
  type VoiceProfileCreateRequest,
  type VoiceProfilePatchRequest,
  type VoiceProfileVerificationEvent,
} from '@/lib/organization-voice-api'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'

export function useVoiceProfiles(organizationPublicId: string) {
  return useQuery({
    queryKey: QUERY_KEYS.organizationVoice.profiles(organizationPublicId),
    queryFn: () => listVoiceProfiles(organizationPublicId),
    enabled: Boolean(organizationPublicId),
    ...QUERY_POLICY.settings,
  })
}

export function useVoiceCatalog(
  organizationPublicId: string,
  capability: VoiceCatalogCapability,
  options: { query?: string; showUnavailable?: boolean } = {},
) {
  return useQuery({
    queryKey: QUERY_KEYS.organizationVoice.catalog(organizationPublicId, capability, options),
    queryFn: () => getOrganizationVoiceCatalog(organizationPublicId, capability, {
      ...options,
      limit: 100,
    }),
    enabled: Boolean(organizationPublicId),
    placeholderData: keepPreviousData,
    ...QUERY_POLICY.settings,
  })
}

function useInvalidateVoiceProfiles(organizationPublicId: string) {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries({
    queryKey: QUERY_KEYS.organizationVoice.profiles(organizationPublicId),
  })
}

export function useCreateVoiceProfile(organizationPublicId: string) {
  const invalidate = useInvalidateVoiceProfiles(organizationPublicId)
  return useMutation({
    mutationFn: (input: VoiceProfileCreateRequest) =>
      createVoiceProfile(organizationPublicId, input),
    onSuccess: invalidate,
  })
}

export function usePatchVoiceProfile(organizationPublicId: string) {
  const invalidate = useInvalidateVoiceProfiles(organizationPublicId)
  return useMutation({
    mutationFn: ({ input, profilePublicId }: {
      input: VoiceProfilePatchRequest
      profilePublicId: string
    }) => patchVoiceProfile(organizationPublicId, profilePublicId, input),
    onSuccess: invalidate,
  })
}

export function useDeleteVoiceProfile(organizationPublicId: string) {
  const invalidate = useInvalidateVoiceProfiles(organizationPublicId)
  return useMutation({
    mutationFn: ({ expectedRevision, profilePublicId }: {
      expectedRevision: number
      profilePublicId: string
    }) => deleteVoiceProfile(organizationPublicId, profilePublicId, expectedRevision),
    onSuccess: invalidate,
  })
}

export function useSetDefaultVoiceProfile(organizationPublicId: string) {
  const invalidate = useInvalidateVoiceProfiles(organizationPublicId)
  return useMutation({
    mutationFn: (input: VoiceDefaultUpdateRequest) =>
      setDefaultVoiceProfile(organizationPublicId, input),
    onSuccess: invalidate,
  })
}

export function useVerifyVoiceProfile(organizationPublicId: string) {
  const invalidate = useInvalidateVoiceProfiles(organizationPublicId)
  return useMutation({
    mutationFn: ({ expectedProfileRevision, onEvent, profilePublicId, signal }: {
      expectedProfileRevision: number
      onEvent: (event: VoiceProfileVerificationEvent) => void
      profilePublicId: string
      signal?: AbortSignal
    }) => verifyVoiceProfile(
      organizationPublicId,
      profilePublicId,
      expectedProfileRevision,
      onEvent,
      signal,
    ),
    onSuccess: invalidate,
  })
}
