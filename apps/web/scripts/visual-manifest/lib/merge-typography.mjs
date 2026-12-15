/**
 * Merge design-system.json role catalog with default.theme.json runtime defaults.
 */

/**
 * @param {Record<string, unknown>} designRole
 * @param {Record<string, unknown> | undefined} themeRole
 */
function mergeRole(designRole, themeRole) {
  const theme = themeRole ?? {}
  return {
    family: theme.family ?? designRole.fontFamily,
    size: theme.size ?? designRole.fontSize,
    line: theme.line ?? designRole.lineHeight,
    weight: theme.weight ?? designRole.fontWeight,
    tracking: theme.tracking ?? designRole.letterSpacing,
    transform: theme.transform ?? designRole.textTransform,
    numeric: theme.numeric ?? designRole.fontVariantNumeric,
    selectedWeight: theme.selectedWeight ?? designRole.selectedFontWeight,
    rowHeight: theme.rowHeight ?? designRole.rowHeight,
    purpose: designRole.purpose,
  }
}

/**
 * @param {import('../../../src/config/design-system.json')} designSystem
 * @param {import('../../../src/config/themes/default.theme.json')} defaultTheme
 */
export function mergeTypographyRoles(designSystem, defaultTheme) {
  const designRoles = designSystem.typography?.roles ?? {}
  const themeRoles = defaultTheme.type?.roles ?? {}
  /** @type {Record<string, ReturnType<typeof mergeRole>>} */
  const merged = {}

  for (const [name, designRole] of Object.entries(designRoles)) {
    merged[name] = mergeRole(designRole, themeRoles[name])
  }

  for (const [name, themeRole] of Object.entries(themeRoles)) {
    if (!merged[name]) {
      merged[name] = mergeRole({}, themeRole)
    }
  }

  return merged
}
