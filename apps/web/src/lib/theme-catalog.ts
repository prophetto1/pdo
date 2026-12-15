import type { ThemeDefinition } from '@/lib/design-system'
import { getBuiltinThemeDefinition } from '@/lib/json-themes'
import type { CustomThemeRecord } from '@/lib/theme-api'

export function customThemeToThemeDefinition(theme: CustomThemeRecord): ThemeDefinition {
  return {
    id: theme.id,
    label: theme.label,
    description: theme.description,
    colorScheme: theme.color_scheme,
    colors: theme.colors,
    type: theme.type,
  }
}

export function resolveThemeDefinition(
  themeId: string,
  customThemes?: CustomThemeRecord[],
): ThemeDefinition | undefined {
  const builtin = getBuiltinThemeDefinition(themeId)
  if (builtin) return builtin
  const custom = customThemes?.find((theme) => theme.id === themeId)
  return custom ? customThemeToThemeDefinition(custom) : undefined
}
