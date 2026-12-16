'use client'

import { useQuery } from '@tanstack/react-query'

import { useAuth } from '@/components/auth/AuthProvider'
import { PdoApiError } from '@/lib/pdo-api'
import {
  normalizePrincipalEmail,
  platformOperatorAccessForPrincipal,
} from '@/lib/platform-operator-access'
import { getPlatformOperatorAccess } from '@/lib/platform-operator-api'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'

export function usePlatformOperatorAccess(enabled = true) {
  const { account, isAuthenticated, isSessionChecking } = useAuth()
  const principalEmail = normalizePrincipalEmail(account?.user.email)

  return useQuery({
    queryKey: QUERY_KEYS.platformOperator.access(principalEmail),
    enabled: enabled && isAuthenticated && !isSessionChecking && Boolean(principalEmail),
    queryFn: async () => {
      try {
        const result = await getPlatformOperatorAccess()
        return platformOperatorAccessForPrincipal(result, principalEmail)
      } catch (error) {
        if (error instanceof PdoApiError && (error.status === 403 || error.status === 401)) {
          return null
        }
        throw error
      }
    },
    // Auth-branch semantics (do not regress): fetched once per session and
    // invalidated explicitly on auth transitions. The server re-authorizes
    // every host request via require_local_runtime_session; this query is route
    // presentation, not a security control. Window focus and remounts must
    // not re-ask "am I an operator".
    ...QUERY_POLICY.auth,
    retry: false,
  })
}
