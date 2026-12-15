'use client'

import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'

import {
  clearLegacyAuthStorage,
  logout as logoutRequest,
} from '@/lib/auth-api'
import { resetClientState } from '@/lib/client-state-reset'
import { AUTH_UNAUTHORIZED_EVENT, PdoApiError } from '@/lib/pdo-api'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import { clearSessionScope, persistSessionScopeFromAuth } from '@/lib/session-scope'
import { fetchUserAccount, type UserAccount } from '@/lib/user-api'

type AuthContextValue = {
  account: UserAccount | undefined
  accountError: Error | null
  clearSession: () => Promise<void>
  establishSession: () => Promise<void>
  isAccountLoading: boolean
  isAuthenticated: boolean
  isSessionChecking: boolean
}

const AuthContext = createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  const [accountProbeEnabled, setAccountProbeEnabled] = useState(true)
  const clearAuthenticatedClientState = useCallback(() => {
    clearSessionScope()
    setAccountProbeEnabled(false)
    resetClientState(queryClient)
  }, [queryClient])

  useEffect(() => {
    clearLegacyAuthStorage()
  }, [])

  useEffect(() => {
    const handleUnauthorized = () => {
      clearAuthenticatedClientState()
    }
    window.addEventListener(AUTH_UNAUTHORIZED_EVENT, handleUnauthorized)
    return () => window.removeEventListener(AUTH_UNAUTHORIZED_EVENT, handleUnauthorized)
  }, [clearAuthenticatedClientState])

  const accountQuery = useQuery({
    queryKey: QUERY_KEYS.user.account,
    queryFn: fetchUserAccount,
    enabled: accountProbeEnabled,
    // Auth-branch semantics (do not regress): the session probe is fetched
    // once per session; login explicitly re-probes via establishSession's
    // fresh fetchQuery. Remounts and window focus must not re-probe.
    ...QUERY_POLICY.auth,
    retry: false,
  })

  const isSessionChecking = accountProbeEnabled && accountQuery.isPending
  const isAuthenticated = accountQuery.isSuccess && Boolean(accountQuery.data?.user)

  useEffect(() => {
    if (!accountProbeEnabled || !accountQuery.isError) return
    if (accountQuery.error instanceof PdoApiError && accountQuery.error.status === 401) {
      clearAuthenticatedClientState()
      return
    }
    clearSessionScope()
    setAccountProbeEnabled(false)
  }, [
    accountProbeEnabled,
    accountQuery.error,
    accountQuery.isError,
    clearAuthenticatedClientState,
  ])

  useEffect(() => {
    if (!accountQuery.isFetched) return
    if (!accountQuery.data || !isAuthenticated) {
      clearSessionScope()
      return
    }
    persistSessionScopeFromAuth(accountQuery.data)
  }, [accountQuery.data, accountQuery.isFetched, isAuthenticated])

  const establishSession = useCallback(async () => {
    clearAuthenticatedClientState()
    setAccountProbeEnabled(true)
    const account = await queryClient.fetchQuery({
      queryKey: QUERY_KEYS.user.account,
      queryFn: fetchUserAccount,
      staleTime: 0,
    })
    persistSessionScopeFromAuth(account)
  }, [clearAuthenticatedClientState, queryClient])

  const clearSession = useCallback(async () => {
    await logoutRequest()
    clearAuthenticatedClientState()
  }, [clearAuthenticatedClientState])

  const value = useMemo<AuthContextValue>(
    () => ({
      account: accountQuery.data,
      accountError: accountQuery.error instanceof Error ? accountQuery.error : null,
      clearSession,
      establishSession,
      isAccountLoading: isAuthenticated && accountQuery.isLoading,
      isAuthenticated,
      isSessionChecking,
    }),
    [
      accountQuery.data,
      accountQuery.error,
      accountQuery.isLoading,
      clearSession,
      establishSession,
      isAuthenticated,
      isSessionChecking,
    ],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const value = useContext(AuthContext)
  if (!value) {
    throw new Error('useAuth must be used within AuthProvider')
  }
  return value
}

/** @deprecated Prefer useAuth().isAuthenticated */
export function isAuthenticatedClient() {
  return false
}
