import type { CustomThemeRecord, ThemeSummary } from '@/lib/theme-api'
import {
  applyThemeColorVariables,
  applyThemeTypeVariables,
  builtInDefaultTheme,
  clearManagedThemeColorVariables,
  mergeThemeWithTypeOverrides,
  type FontFaceOption,
  type ThemeTypeOverrides,
} from '@/lib/design-system'
import { managedThemeColorKeys } from '@/lib/json-themes'
import { resolveThemeDefinition } from '@/lib/theme-catalog'

export type WorkbenchFontSlotSnapshot = {
  cssVariable: string
  selected: string
  options: FontFaceOption[]
}

export type WorkbenchAppearanceSnapshot = {
  themeId: string
  themes: ThemeSummary[]
  customThemes?: CustomThemeRecord[]
  typeOverrides: ThemeTypeOverrides
  fontSlots: WorkbenchFontSlotSnapshot[]
  defaultThemeId: string
}

export function applyThemeClassesToDocument(
  themes: ThemeSummary[],
  selectedTheme: string,
  defaultThemeId: string,
) {
  const root = document.documentElement

  const managed = new Set<string>()
  for (const theme of themes) {
    for (const className of theme.html_classes ?? []) {
      managed.add(className)
    }
  }
  for (const className of managed) {
    root.classList.remove(className)
  }

  const selected = themes.find((theme) => theme.id === selectedTheme) ?? themes[0]
  for (const className of selected?.html_classes ?? []) {
    root.classList.add(className)
  }

  root.dataset.theme = selected?.id ?? defaultThemeId
  if (selected?.color_scheme) {
    root.style.colorScheme = selected.color_scheme
  }
}

/** Single DOM apply path for persisted theme settings. */
export function applyWorkbenchAppearanceToDocument(snapshot: WorkbenchAppearanceSnapshot) {
  const root = document.documentElement

  applyThemeClassesToDocument(snapshot.themes, snapshot.themeId, snapshot.defaultThemeId)

  const themeDefinition = resolveThemeDefinition(snapshot.themeId, snapshot.customThemes)
  clearManagedThemeColorVariables(root, managedThemeColorKeys)
  if (themeDefinition) {
    applyThemeColorVariables(root, themeDefinition)
    if (themeDefinition.colorScheme) {
      root.style.colorScheme = themeDefinition.colorScheme
    }
  }

  const typographyTheme = mergeThemeWithTypeOverrides(builtInDefaultTheme, snapshot.typeOverrides)
  applyThemeTypeVariables(root, typographyTheme)

  for (const slot of snapshot.fontSlots) {
    const option = slot.options.find((candidate) => candidate.value === slot.selected)
    if (option) {
      root.style.setProperty(slot.cssVariable, option.stack)
    }
  }
}

export function collectAppearanceFontFaceIds(
  fontSlots: WorkbenchFontSlotSnapshot[],
  typeOverrides?: ThemeTypeOverrides,
): string[] {
  const ids = new Set(fontSlots.map((slot) => slot.selected).filter((value) => value.length > 0))

  for (const role of Object.values(typeOverrides?.roles ?? {})) {
    const family = role.family
    if (family && family !== 'ui' && family !== 'display' && family !== 'prose' && family !== 'mono') {
      ids.add(family)
    }
  }

  return [...ids]
}
