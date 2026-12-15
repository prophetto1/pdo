import { pdoJson } from '@/lib/pdo-api'

export type ThemeSummary = {
  id: string
  label: string
  description: string
  color_scheme: 'light' | 'dark'
  html_classes: string[]
  is_custom?: boolean
}

export type ThemeCatalog = {
  items: ThemeSummary[]
  selected_theme: string
}

export type FontSlot = 'ui' | 'display' | 'prose' | 'mono'

export type AppShellLayoutVariant = 'inset' | 'floating' | 'sidebar'

export const APP_SHELL_LAYOUT_VARIANTS: readonly AppShellLayoutVariant[] = [
  'inset',
  'floating',
  'sidebar',
]

export const DEFAULT_APP_SHELL_LAYOUT_VARIANT: AppShellLayoutVariant = 'floating'

export type TypographyRoleOverride = {
  family?: string
  size?: string
  line?: string
  weight?: number | string
}

export type TypeOverrides = {
  roles?: Record<string, TypographyRoleOverride>
}

export type CustomThemeRecord = {
  id: string
  label: string
  description?: string
  color_scheme: 'light' | 'dark'
  html_classes: string[]
  colors: Record<string, string>
  fonts?: Partial<Record<FontSlot, string>>
  type?: TypeOverrides
}

export type WorkbenchSettings = {
  selected_theme?: string
  app_shell_layout?: AppShellLayoutVariant
  fonts?: Partial<Record<FontSlot, string>>
  type_overrides?: TypeOverrides
  custom_themes?: CustomThemeRecord[]
  [key: string]: unknown
}

export function listThemes() {
  return pdoJson<ThemeCatalog>('/api/themes')
}

export function getSettings() {
  return pdoJson<WorkbenchSettings>('/api/settings')
}

export function patchSettings(settings: WorkbenchSettings) {
  return pdoJson<WorkbenchSettings>('/api/settings', {
    method: 'PATCH',
    body: JSON.stringify(settings),
  })
}
