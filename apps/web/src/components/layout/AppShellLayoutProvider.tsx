'use client'

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  type ReactNode,
} from 'react'

import { AppThemeContext } from '@/components/theme/AppThemeProvider'
import {
  DEFAULT_APP_SHELL_LAYOUT_VARIANT as API_DEFAULT_APP_SHELL_LAYOUT_VARIANT,
  type AppShellLayoutVariant,
} from '@/lib/theme-api'

export type { AppShellLayoutVariant } from '@/lib/theme-api'

export const DEFAULT_APP_SHELL_LAYOUT_VARIANT: AppShellLayoutVariant =
  API_DEFAULT_APP_SHELL_LAYOUT_VARIANT

export const APP_SHELL_LAYOUT_OPTIONS: readonly {
  value: AppShellLayoutVariant
  label: string
  description: string
}[] = [
  {
    value: 'inset',
    label: 'Inset',
    description: 'Rounded content panel with the workspace rail blended into the canvas.',
  },
  {
    value: 'floating',
    label: 'Floating',
    description: 'Detached rail with a flat content canvas.',
  },
  {
    value: 'sidebar',
    label: 'Sidebar',
    description: 'Traditional full-height rail attached to the viewport edge.',
  },
]

type AppShellLayoutContextValue = {
  defaultVariant: AppShellLayoutVariant
  resetVariant: () => void
  setVariant: (variant: AppShellLayoutVariant) => void
  variant: AppShellLayoutVariant
}

const AppShellLayoutContext = createContext<AppShellLayoutContextValue | null>(null)

function draftVariantReducer(
  _current: AppShellLayoutVariant | null,
  nextVariant: AppShellLayoutVariant | null,
) {
  return nextVariant
}

/**
 * Shell layout draft state. Prefers AppThemeProvider when present; falls back
 * to the API default so AppShell never crashes outside the theme tree.
 */
export function AppShellLayoutProvider({ children }: { children: ReactNode }) {
  const theme = useContext(AppThemeContext)
  const appShellLayout = theme.appShellLayout ?? DEFAULT_APP_SHELL_LAYOUT_VARIANT
  const setAppShellLayout = theme.setAppShellLayout
  const [draftVariant, setDraftVariant] = useReducer(draftVariantReducer, null)
  const variant = draftVariant ?? appShellLayout

  useEffect(() => {
    setDraftVariant(null)
  }, [appShellLayout])

  const setVariant = useCallback((nextVariant: AppShellLayoutVariant) => {
    setDraftVariant(nextVariant)
  }, [])

  const resetVariant = useCallback(() => {
    setDraftVariant(DEFAULT_APP_SHELL_LAYOUT_VARIANT)
    setAppShellLayout(DEFAULT_APP_SHELL_LAYOUT_VARIANT)
  }, [setAppShellLayout])

  const value = useMemo<AppShellLayoutContextValue>(
    () => ({
      defaultVariant: DEFAULT_APP_SHELL_LAYOUT_VARIANT,
      resetVariant,
      setVariant,
      variant,
    }),
    [resetVariant, setVariant, variant],
  )

  return <AppShellLayoutContext.Provider value={value}>{children}</AppShellLayoutContext.Provider>
}

export function useAppShellLayout() {
  const context = useContext(AppShellLayoutContext)

  if (!context) {
    throw new Error('useAppShellLayout must be used inside AppShellLayoutProvider')
  }

  return context
}

export function useAppShellLayoutVariant() {
  return useAppShellLayout().variant
}
