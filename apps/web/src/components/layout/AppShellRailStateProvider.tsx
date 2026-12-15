'use client'

import {
  createContext,
  type ReactNode,
  useContext,
  useEffect,
  useMemo,
} from 'react'

import { useShellUiStore } from '@/stores/shell-ui-store'

type AppShellRailStateContextValue = {
  railExpanded: boolean
  setRailExpanded: (expanded: boolean) => void
}

const AppShellRailStateContext = createContext<AppShellRailStateContextValue | null>(null)

export function AppShellRailStateProvider({
  children,
  /** Icon-rail default: matches the Create-style narrow left column. */
  defaultExpanded = false,
}: {
  children: ReactNode
  defaultExpanded?: boolean
}) {
  const railExpanded = useShellUiStore((state) => state.railExpanded)
  const initializeRail = useShellUiStore((state) => state.initializeRail)
  const setRailExpanded = useShellUiStore((state) => state.setRailExpanded)

  useEffect(() => {
    initializeRail(defaultExpanded)
  }, [defaultExpanded, initializeRail])

  const value = useMemo(
    () => ({
      railExpanded,
      setRailExpanded,
    }),
    [railExpanded, setRailExpanded],
  )

  return (
    <AppShellRailStateContext.Provider value={value}>
      {children}
    </AppShellRailStateContext.Provider>
  )
}

export function useOptionalAppShellRailState() {
  return useContext(AppShellRailStateContext)
}
