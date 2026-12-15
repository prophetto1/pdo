import { createContext, useContext, type ReactNode } from 'react'

import type { ClientSessionScope } from '@/lib/session-scope'

const SessionScopeContext = createContext<ClientSessionScope | null>(null)

export function SessionScopeProvider({
  scope,
  children,
}: {
  scope: ClientSessionScope
  children: ReactNode
}) {
  return <SessionScopeContext.Provider value={scope}>{children}</SessionScopeContext.Provider>
}

export function useSessionScope(): ClientSessionScope {
  const scope = useContext(SessionScopeContext)
  if (!scope) {
    throw new Error('useSessionScope requires SessionScopeProvider')
  }
  return scope
}
