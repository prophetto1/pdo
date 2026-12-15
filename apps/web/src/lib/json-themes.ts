import builtinThemesDocument from '@/config/builtin-themes.json'

import type { FontSlotName, ThemeDefinition } from '@/lib/design-system'
import type { ThemeSummary } from '@/lib/theme-api'

export type JsonThemeRecord = {
  id: string
  label: string
  description: string
  colorScheme: 'light' | 'dark'
  htmlClasses: string[]
  default?: boolean
  colors: Record<string, string>
  fonts?: Partial<Record<FontSlotName, string>>
  type?: ThemeDefinition['type']
}

export type BuiltinThemesDocument = {
  version: number
  source: string
  colorKeys: string[]
  themes: JsonThemeRecord[]
}

const typedBuiltinThemesDocument = builtinThemesDocument as BuiltinThemesDocument

export const managedThemeColorKeys = typedBuiltinThemesDocument.colorKeys

export const builtinJsonThemes: JsonThemeRecord[] = typedBuiltinThemesDocument.themes

export function jsonThemeToThemeDefinition(theme: JsonThemeRecord): ThemeDefinition {
  return {
    id: theme.id,
    label: theme.label,
    description: theme.description,
    colorScheme: theme.colorScheme,
    colors: theme.colors,
    type: theme.type,
  }
}

export function getBuiltinJsonTheme(themeId: string): JsonThemeRecord | undefined {
  return builtinJsonThemes.find((theme) => theme.id === themeId)
}

export function getBuiltinThemeDefinition(themeId: string): ThemeDefinition | undefined {
  const theme = getBuiltinJsonTheme(themeId)
  return theme ? jsonThemeToThemeDefinition(theme) : undefined
}

export function builtinThemeSummaries(): ThemeSummary[] {
  return builtinJsonThemes.map((theme) => ({
    id: theme.id,
    label: theme.label,
    description: theme.description,
    color_scheme: theme.colorScheme,
    html_classes: theme.htmlClasses,
  }))
}

export function defaultBuiltinThemeId(): string {
  const defaultTheme = builtinJsonThemes.find((theme) => theme.default)
  return defaultTheme?.id ?? builtinJsonThemes[0]?.id ?? 'night'
}
