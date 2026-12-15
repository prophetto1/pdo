'use client'

/**
 * Shared workbench helpers formerly colocated with the left people/customizations rail.
 * That rail content was removed from the page; sticky mention helper remains for chat send.
 */

/** Prepend sticky @mentions to outbound text if missing. */
export function applyStickyMentions(text: string, stickyNames: string[]): string {
  const trimmed = text.trim()
  if (!trimmed || stickyNames.length === 0) return text
  const missing = stickyNames.filter((name) => {
    return !new RegExp(
      `@${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?![\\w-])`,
      'i',
    ).test(trimmed)
  })
  if (missing.length === 0) return text
  return `${missing.map((name) => `@${name}`).join(' ')} ${trimmed}`
}
