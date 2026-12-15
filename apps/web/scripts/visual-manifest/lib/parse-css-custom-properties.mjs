/**
 * Extract CSS custom properties from a theme block (e.g. .dark { ... }).
 */

const CUSTOM_PROPERTY_PATTERN = /--([a-zA-Z0-9-_]+)\s*:\s*([^;]+);/g

/**
 * @param {string} cssBlock
 * @returns {Record<string, string>}
 */
export function parseCssCustomProperties(cssBlock) {
  const properties = {}
  let match

  while ((match = CUSTOM_PROPERTY_PATTERN.exec(cssBlock)) !== null) {
    const name = `--${match[1]}`
    const value = match[2].trim()
    if (value) {
      properties[name] = value
    }
  }

  return properties
}
