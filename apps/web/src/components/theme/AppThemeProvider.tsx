import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
} from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { useAuth } from '@/components/auth/AuthProvider'
import {
  fontSlotCatalog,
  type ThemeTypeOverrides,
} from '@/lib/design-system'
import { ensureFontFacePackagesLoaded, loadDefaultManifestFontFaces } from '@/lib/font-face-loader'
import { builtinThemeSummaries, defaultBuiltinThemeId } from '@/lib/json-themes'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import {
  APP_SHELL_LAYOUT_VARIANTS,
  DEFAULT_APP_SHELL_LAYOUT_VARIANT,
  getSettings,
  listThemes,
  patchSettings,
  type AppShellLayoutVariant,
  type CustomThemeRecord,
  type ThemeSummary,
  type WorkbenchSettings,
} from '@/lib/theme-api'
import {
  applyWorkbenchAppearanceToDocument,
  collectAppearanceFontFaceIds,
  type WorkbenchAppearanceSnapshot,
} from '@/lib/workbench-appearance-runtime'

const DEFAULT_THEME_ID = defaultBuiltinThemeId()
const BUILTIN_THEME_SUMMARIES = builtinThemeSummaries()
const SELECTABLE_THEME_IDS = new Set(['day', 'night'])

function isAppShellLayoutVariant(value: unknown): value is AppShellLayoutVariant {
  return typeof value === 'string'
    && APP_SHELL_LAYOUT_VARIANTS.includes(value as AppShellLayoutVariant)
}

type AppThemeContextValue = {
  appShellLayout: AppShellLayoutVariant
  setAppShellLayout: (layout: AppShellLayoutVariant) => void
  selectedTheme: string
  setTheme: (themeId: 'day' | 'night') => void
  themes: ThemeSummary[]
}

const FALLBACK_THEMES = BUILTIN_THEME_SUMMARIES.filter((theme) =>
  SELECTABLE_THEME_IDS.has(theme.id),
)

/** Always-defined default so rail/theme consumers never hard-crash outside the provider. */
const DEFAULT_APP_THEME_VALUE: AppThemeContextValue = {
  appShellLayout: DEFAULT_APP_SHELL_LAYOUT_VARIANT,
  setAppShellLayout: () => undefined,
  selectedTheme: DEFAULT_THEME_ID,
  setTheme: () => undefined,
  themes: FALLBACK_THEMES,
}

export const AppThemeContext = createContext<AppThemeContextValue>(DEFAULT_APP_THEME_VALUE)

function AppThemeProviderInner({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  const { isAuthenticated: sessionReady } = useAuth()
  const themesQuery = useQuery({
    queryKey: QUERY_KEYS.appTheme.themes,
    queryFn: listThemes,
    enabled: sessionReady,
    ...QUERY_POLICY.settings,
  })
  const settingsQuery = useQuery({
    queryKey: QUERY_KEYS.appTheme.settings,
    queryFn: getSettings,
    enabled: sessionReady,
    ...QUERY_POLICY.settings,
  })

  const settingsData = settingsQuery.data ?? {}
  const runtimeThemes = useMemo<ThemeSummary[]>(() => {
    const catalog = themesQuery.data?.items
    return catalog && catalog.length > 0 ? catalog : BUILTIN_THEME_SUMMARIES
  }, [themesQuery.data?.items])
  const themes = useMemo<ThemeSummary[]>(() => {
    const selectable = runtimeThemes.filter((theme) => SELECTABLE_THEME_IDS.has(theme.id))
    if (selectable.length === SELECTABLE_THEME_IDS.size) return selectable
    return FALLBACK_THEMES
  }, [runtimeThemes])
  const customThemes = useMemo<CustomThemeRecord[]>(() => {
    const raw = settingsData.custom_themes
    return Array.isArray(raw) ? (raw as CustomThemeRecord[]) : []
  }, [settingsData.custom_themes])

  const requestedTheme = settingsData.selected_theme ?? themesQuery.data?.selected_theme
  const selectedTheme =
    typeof requestedTheme === 'string'
      && runtimeThemes.some((theme) => theme.id === requestedTheme)
      ? requestedTheme
      : DEFAULT_THEME_ID
  const appShellLayout = isAppShellLayoutVariant(settingsData.app_shell_layout)
    ? settingsData.app_shell_layout
    : DEFAULT_APP_SHELL_LAYOUT_VARIANT

  const savedFonts = settingsData.fonts
  const fontSlots = useMemo(() => {
    return fontSlotCatalog().map((entry) => {
      const saved = savedFonts?.[entry.slot]
      return {
        cssVariable: entry.cssVariable,
        options: entry.options,
        selected:
          typeof saved === 'string' && entry.options.some((option) => option.value === saved)
            ? saved
            : entry.default,
      }
    })
  }, [savedFonts])
  const typeOverrides = useMemo<ThemeTypeOverrides>(() => {
    const rawOverrides = settingsData.type_overrides
    return rawOverrides && typeof rawOverrides === 'object' ? rawOverrides : { roles: {} }
  }, [settingsData.type_overrides])

  const persistedAppearance = useMemo<WorkbenchAppearanceSnapshot>(
    () => ({
      themeId: selectedTheme,
      themes: runtimeThemes,
      customThemes,
      typeOverrides,
      fontSlots,
      defaultThemeId: DEFAULT_THEME_ID,
    }),
    [customThemes, fontSlots, runtimeThemes, selectedTheme, typeOverrides],
  )

  useEffect(() => {
    void loadDefaultManifestFontFaces()
  }, [])

  useEffect(() => {
    applyWorkbenchAppearanceToDocument(persistedAppearance)
  }, [persistedAppearance])

  useEffect(() => {
    void ensureFontFacePackagesLoaded(
      collectAppearanceFontFaceIds(fontSlots, typeOverrides),
    )
  }, [fontSlots, typeOverrides])

  const updateSettingsMutation = useMutation({
    mutationFn: patchSettings,
    onMutate: async (incomingSettings: WorkbenchSettings) => {
      await queryClient.cancelQueries({ queryKey: QUERY_KEYS.appTheme.settings })
      const previousSettings = queryClient.getQueryData<WorkbenchSettings>(
        QUERY_KEYS.appTheme.settings,
      )
      const baseSettings = previousSettings ?? {}
      queryClient.setQueryData<WorkbenchSettings>(QUERY_KEYS.appTheme.settings, {
        ...baseSettings,
        ...incomingSettings,
        fonts: { ...(baseSettings.fonts ?? {}), ...(incomingSettings.fonts ?? {}) },
        custom_themes: incomingSettings.custom_themes ?? baseSettings.custom_themes,
      })
      return { previousSettings }
    },
    onError: (_error, _incomingSettings, context) => {
      queryClient.setQueryData(QUERY_KEYS.appTheme.settings, context?.previousSettings)
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.appTheme.settings })
    },
  })

  const setAppShellLayout = useCallback(
    (layout: AppShellLayoutVariant) => {
      if (!isAppShellLayoutVariant(layout)) return
      updateSettingsMutation.mutate({ app_shell_layout: layout })
    },
    [updateSettingsMutation],
  )

  const setTheme = useCallback(
    (themeId: 'day' | 'night') => {
      if (!SELECTABLE_THEME_IDS.has(themeId)) return
      updateSettingsMutation.mutate({ selected_theme: themeId })
    },
    [updateSettingsMutation],
  )

  const value = useMemo<AppThemeContextValue>(
    () => ({
      appShellLayout,
      setAppShellLayout,
      selectedTheme,
      setTheme,
      themes,
    }),
    [appShellLayout, selectedTheme, setAppShellLayout, setTheme, themes],
  )

  return <AppThemeContext.Provider value={value}>{children}</AppThemeContext.Provider>
}

/**
 * Outer shell always mounts. If authenticated theme loading throws, children
 * still receive the default day/night theme context instead of a hard crash.
 */
export function AppThemeProvider({ children }: { children: ReactNode }) {
  return <AppThemeProviderInner>{children}</AppThemeProviderInner>
}

export function useAppTheme() {
  return useContext(AppThemeContext)
}
