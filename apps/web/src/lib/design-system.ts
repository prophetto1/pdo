import type { CSSProperties } from 'react'

import visualManifest from '@/config/visual.manifest.json'

type VisualManifest = typeof visualManifest

type FontFamilyName = keyof VisualManifest['fonts']
export type TypographyRoleName = keyof VisualManifest['typography']['roles']

export type ThemeTypographyRole = {
  family?: string
  size?: string
  line?: string
  weight?: number | string
  selectedWeight?: number | string
  tracking?: string
  transform?: string
  numeric?: string
  rowHeight?: string
}

type ManifestTypographyRole = ThemeTypographyRole & { purpose?: string }

type TypographyRole<Name extends TypographyRoleName = TypographyRoleName> = {
  fontFamily: string
  fontSize: string
  lineHeight: string
  fontWeight: number | string
  letterSpacing?: string
  textTransform?: string
  fontVariantNumeric?: string
  selectedFontWeight?: number | string
  rowHeight?: string
  purpose?: string
}

export type ThemeDefinition = {
  id: string
  label: string
  description?: string
  extends?: string
  colorScheme?: 'light' | 'dark'
  colors?: Record<string, string>
  type?: {
    scales?: Record<string, number>
    roles?: Record<string, ThemeTypographyRole>
    areas?: Record<string, ThemeTypographyRole>
  }
}

export type ThemePreset = VisualManifest['presets'][number]

export const visualManifestConfig = visualManifest
export const themePresets = visualManifest.presets

const defaultPreset =
  visualManifest.presets.find((preset) => preset.default) ?? visualManifest.presets[0]

function colorSchemeLiteral(value: string | undefined): ThemeDefinition['colorScheme'] {
  return value === 'light' || value === 'dark' ? value : undefined
}

/** @deprecated Use visualManifestConfig — kept for transitional imports. */
export const designSystem = {
  version: visualManifest.version,
  fontFamilies: visualManifest.fonts,
  typography: { roles: visualManifest.typography.roles },
}

export const builtInDefaultTheme: ThemeDefinition = {
  id: visualManifest.id,
  label: visualManifest.label,
  description: visualManifest.description,
  colorScheme: colorSchemeLiteral(defaultPreset?.colorScheme),
  type: {
    roles: visualManifest.typography.roles as Record<string, ThemeTypographyRole>,
  },
}

export type FontSlotName = keyof VisualManifest['fonts']
export type FontFaceOption = { value: string; label: string; stack: string }
export type ThemeTypeOverrides = {
  roles?: Record<string, ThemeTypographyRole>
}
export type FontSlotCatalogEntry = {
  slot: FontSlotName
  cssVariable: string
  default: string
  options: FontFaceOption[]
}

function manifestRoleToCatalogRole(role: ManifestTypographyRole): TypographyRole {
  return {
    fontFamily: role.family ?? 'ui',
    fontSize: role.size ?? 'inherit',
    lineHeight: role.line ?? 'normal',
    fontWeight: role.weight ?? 400,
    letterSpacing: role.tracking,
    textTransform: role.transform,
    fontVariantNumeric: role.numeric,
    selectedFontWeight: role.selectedWeight,
    rowHeight: role.rowHeight,
    purpose: role.purpose,
  }
}

/** The selectable typeface catalog per font-family slot, driven by visual.manifest.json. */
export function fontSlotCatalog(): FontSlotCatalogEntry[] {
  return (Object.keys(visualManifest.fonts) as FontSlotName[]).map((slot) => {
    const family = visualManifest.fonts[slot]
    const options = family.options ?? []
    return {
      slot,
      cssVariable: family.cssVariable,
      default: family.default ?? options[0]?.value ?? '',
      options,
    }
  })
}

function fontFamilyValue(fontFamilyName: string) {
  const fontFamily = visualManifest.fonts[fontFamilyName as FontFamilyName]
  if (fontFamily) {
    return `var(${fontFamily.cssVariable})`
  }

  for (const catalogEntry of fontSlotCatalog()) {
    const option = catalogEntry.options.find((candidate) => candidate.value === fontFamilyName)
    if (option) {
      return option.stack
    }
  }

  return 'inherit'
}

function roleCssVarStem(roleName: string) {
  return roleName.replace(/[^a-zA-Z0-9]+/g, '-').replace(/^-|-$/g, '').toLowerCase()
}

function roleCssVarName(roleName: TypographyRoleName, token: string) {
  return `--type-${roleCssVarStem(String(roleName))}-${token}`
}

function cssVarReference(roleName: TypographyRoleName, token: string, fallback?: string | number) {
  const variableName = roleCssVarName(roleName, token)
  return fallback === undefined ? `var(${variableName})` : `var(${variableName}, ${fallback})`
}

function getDefaultThemeRole(roleName: TypographyRoleName): ThemeTypographyRole {
  return (visualManifest.typography.roles[roleName] as ThemeTypographyRole | undefined) ?? {}
}

function roleValue(value: string | number | undefined) {
  return value === undefined ? undefined : String(value)
}

export function themeTypeVariableEntries(theme: ThemeDefinition = builtInDefaultTheme) {
  const entries: Array<[string, string]> = []
  const roles = theme.type?.roles ?? {}

  for (const [roleName, role] of Object.entries(roles)) {
    const typedRoleName = roleName as TypographyRoleName
    if (role.family) {
      entries.push([roleCssVarName(typedRoleName, 'family'), fontFamilyValue(role.family)])
    }
    if (role.size) {
      entries.push([roleCssVarName(typedRoleName, 'size'), role.size])
    }
    if (role.line) {
      entries.push([roleCssVarName(typedRoleName, 'line'), role.line])
    }
    const weight = roleValue(role.weight)
    if (weight) {
      entries.push([roleCssVarName(typedRoleName, 'weight'), weight])
    }
    const selectedWeight = roleValue(role.selectedWeight)
    if (selectedWeight) {
      entries.push([roleCssVarName(typedRoleName, 'selected-weight'), selectedWeight])
    }
    if (role.tracking) {
      entries.push([roleCssVarName(typedRoleName, 'tracking'), role.tracking])
    }
    if (role.transform) {
      entries.push([roleCssVarName(typedRoleName, 'transform'), role.transform])
    }
    if (role.numeric) {
      entries.push([roleCssVarName(typedRoleName, 'numeric'), role.numeric])
    }
    if (role.rowHeight) {
      entries.push([roleCssVarName(typedRoleName, 'row-height'), role.rowHeight])
    }
  }

  return entries
}

export function applyThemeTypeVariables(root: HTMLElement, theme: ThemeDefinition = builtInDefaultTheme) {
  for (const [name, value] of themeTypeVariableEntries(theme)) {
    root.style.setProperty(name, value)
  }
}

export function themeColorVariableEntries(theme: ThemeDefinition) {
  const colors = theme.colors ?? {}
  return Object.entries(colors).filter(([name, value]) => name.startsWith('--') && value)
}

export function applyThemeColorVariables(root: HTMLElement, theme: ThemeDefinition) {
  for (const [name, value] of themeColorVariableEntries(theme)) {
    root.style.setProperty(name, value)
  }
}

export function clearManagedThemeColorVariables(root: HTMLElement, colorKeys: readonly string[]) {
  for (const name of colorKeys) {
    root.style.removeProperty(name)
  }
}

export function mergeThemeWithTypeOverrides(
  theme: ThemeDefinition = builtInDefaultTheme,
  overrides?: ThemeTypeOverrides,
): ThemeDefinition {
  const overrideRoles = overrides?.roles ?? {}
  if (Object.keys(overrideRoles).length === 0) {
    return theme
  }

  const roles = { ...(theme.type?.roles ?? {}) }
  for (const [roleName, roleOverride] of Object.entries(overrideRoles)) {
    roles[roleName] = {
      ...(roles[roleName] ?? {}),
      ...roleOverride,
    }
  }

  return {
    ...theme,
    type: {
      ...(theme.type ?? {}),
      roles,
    },
  }
}

export type TypographyRoleGroup = {
  id: FontSlotName
  label: string
  roles: TypographyRoleView[]
}

export type TypographyRoleView = {
  name: TypographyRoleName
  defaultRole: ThemeTypographyRole
  overrideRole: ThemeTypographyRole
  resolvedRole: ThemeTypographyRole
  isCustomized: boolean
}

export const FONT_SLOT_LABELS: Record<FontSlotName, string> = {
  ui: 'Interface',
  display: 'Display',
  prose: 'Reading',
  mono: 'Code',
}

const TYPOGRAPHY_GROUP_LABELS = FONT_SLOT_LABELS

export function fontSlotForRole(role: ThemeTypographyRole): FontSlotName {
  const family = role.family
  if (family === 'display' || family === 'prose' || family === 'mono') return family
  return 'ui'
}

export function isFontSlotName(value: string | undefined): value is FontSlotName {
  return value === 'ui' || value === 'display' || value === 'prose' || value === 'mono'
}

export function resolveRoleFontFaceId(
  manifestRole: ThemeTypographyRole,
  overrideRole: ThemeTypographyRole,
  fontSlots: ReadonlyArray<{ slot: FontSlotName; selected: string }>,
): string {
  const slot = fontSlotForRole(manifestRole)
  const slotDefault = fontSlots.find((entry) => entry.slot === slot)?.selected ?? ''

  if (overrideRole.family) {
    if (!isFontSlotName(overrideRole.family)) return overrideRole.family
    return fontSlots.find((entry) => entry.slot === overrideRole.family)?.selected ?? slotDefault
  }

  return slotDefault
}

function roleGroupId(roleName: string, role: ThemeTypographyRole): FontSlotName {
  if (role.family === 'display') return 'display'
  if (role.family === 'prose') return 'prose'
  if (role.family === 'mono') return 'mono'
  if (roleName.startsWith('display.')) return 'display'
  if (roleName.startsWith('prose.')) return 'prose'
  if (roleName.startsWith('code.')) return 'mono'
  return 'ui'
}

function roleHasAppearanceOverride(
  defaultRole: ThemeTypographyRole,
  overrideRole: ThemeTypographyRole,
  fontSlots: ReadonlyArray<{ slot: FontSlotName; selected: string }>,
): boolean {
  const keys = ['size', 'line', 'weight'] as const
  if (
    keys.some((key) => {
      const override = overrideRole[key]
      if (override === undefined || override === '') return false
      const baseline = defaultRole[key]
      return String(override) !== String(baseline ?? '')
    })
  ) {
    return true
  }

  const baselineFace = resolveRoleFontFaceId(defaultRole, {}, fontSlots)
  const currentFace = resolveRoleFontFaceId(defaultRole, overrideRole, fontSlots)
  return currentFace !== baselineFace
}

export function typographyRoleGroups(
  overrides?: ThemeTypeOverrides,
  fontSlots: ReadonlyArray<{ slot: FontSlotName; selected: string }> = [],
): TypographyRoleGroup[] {
  const groups = new Map<FontSlotName, TypographyRoleView[]>()
  for (const slot of Object.keys(visualManifest.fonts) as FontSlotName[]) {
    groups.set(slot, [])
  }

  const defaultRoles = builtInDefaultTheme.type?.roles ?? {}
  const overrideRoles = overrides?.roles ?? {}
  const mergedTheme = mergeThemeWithTypeOverrides(builtInDefaultTheme, overrides)
  const mergedRoles = mergedTheme.type?.roles ?? {}

  for (const roleName of Object.keys(defaultRoles) as TypographyRoleName[]) {
    const defaultRole = defaultRoles[String(roleName)] ?? {}
    const overrideRole = overrideRoles[String(roleName)] ?? {}
    const resolvedRole = mergedRoles[String(roleName)] ?? defaultRole
    const groupId = roleGroupId(String(roleName), defaultRole)
    const groupRoles = groups.get(groupId)
    if (!groupRoles) continue
    groupRoles.push({
      name: roleName,
      defaultRole,
      overrideRole,
      resolvedRole,
      isCustomized: roleHasAppearanceOverride(defaultRole, overrideRole, fontSlots),
    })
  }

  return (Object.keys(TYPOGRAPHY_GROUP_LABELS) as FontSlotName[])
    .map((id) => ({
      id,
      label: TYPOGRAPHY_GROUP_LABELS[id],
      roles: groups.get(id) ?? [],
    }))
    .filter((group) => group.roles.length > 0)
}

export function getTypographyRole<Name extends TypographyRoleName>(roleName: Name): TypographyRole<Name> {
  const role = visualManifest.typography.roles[roleName]
  return manifestRoleToCatalogRole(role) as TypographyRole<Name>
}

export function typographyStyle(roleName: TypographyRoleName): CSSProperties {
  const role = getTypographyRole(roleName)
  const defaultThemeRole = getDefaultThemeRole(roleName)
  const family = defaultThemeRole.family ?? role.fontFamily
  const size = defaultThemeRole.size ?? role.fontSize
  const line = defaultThemeRole.line ?? role.lineHeight
  const weight = defaultThemeRole.weight ?? role.fontWeight
  const tracking = defaultThemeRole.tracking ?? role.letterSpacing
  const transform = defaultThemeRole.transform ?? role.textTransform
  const numeric = defaultThemeRole.numeric ?? role.fontVariantNumeric

  return {
    fontFamily: cssVarReference(roleName, 'family', fontFamilyValue(family)),
    fontSize: cssVarReference(roleName, 'size', size),
    fontWeight: cssVarReference(roleName, 'weight', weight),
    lineHeight: cssVarReference(roleName, 'line', line),
    letterSpacing: tracking ? cssVarReference(roleName, 'tracking', tracking) : undefined,
    textTransform: transform
      ? (cssVarReference(roleName, 'transform', transform) as CSSProperties['textTransform'])
      : undefined,
    fontVariantNumeric: numeric ? cssVarReference(roleName, 'numeric', numeric) : undefined,
  }
}

export function rowTypographyStyle(roleName: TypographyRoleName): CSSProperties {
  const role = getTypographyRole(roleName)
  const defaultThemeRole = getDefaultThemeRole(roleName)
  const rowHeight = defaultThemeRole.rowHeight ?? role.rowHeight

  return {
    ...typographyStyle(roleName),
    height: rowHeight ? cssVarReference(roleName, 'row-height', rowHeight) : undefined,
  }
}
