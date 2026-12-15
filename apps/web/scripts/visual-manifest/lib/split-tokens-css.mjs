/**
 * Split tokens.css into a file header and banner-delimited sections.
 * Sections preserve exact source text for byte-parity emit.
 */

const SECTION_BANNER = /(?=\/\* ═)/

/**
 * @param {string} content
 * @returns {{ header: string, sections: Array<{ id: string, content: string }> }}
 */
export function splitTokensCss(content) {
  const normalized = content.replace(/\r\n/g, '\n')
  const firstBanner = normalized.indexOf('/* ═')
  if (firstBanner < 0) {
    throw new Error('tokens.css: expected banner-delimited sections')
  }

  const header = normalized.slice(0, firstBanner)
  const remainder = normalized.slice(firstBanner)
  const chunks = remainder.split(SECTION_BANNER).filter((chunk) => chunk.trim().length > 0)

  return {
    header,
    sections: chunks.map((content, index) => ({
      id: inferSectionId(content, index),
      content,
    })),
  }
}

/**
 * @param {string} bannerSection
 * @param {number} index
 */
function inferSectionId(bannerSection, index) {
  const banner = bannerSection.slice(0, Math.min(bannerSection.length, 400))
  if (banner.includes('PRIMITIVES — theme-independent') && !banner.includes('PRIMITIVE SCALES')) {
    return 'primitives'
  }
  if (banner.includes('PRIMITIVE SCALES')) {
    return 'scales'
  }
  if (banner.includes('THEME: DAY')) {
    return 'preset-day'
  }
  if (banner.includes('THEME: NIGHT')) {
    return 'preset-night'
  }
  if (banner.includes('THEME: CATPPUCCIN')) {
    return 'preset-catppuccin'
  }
  if (banner.includes('THEME: EMBER')) {
    return 'preset-ember'
  }
  if (banner.includes('THEME: GRAPHITE')) {
    return 'preset-graphite'
  }
  if (banner.includes('@THEME REGISTRATION')) {
    return 'tailwind-registration'
  }
  return `section-${index}`
}
