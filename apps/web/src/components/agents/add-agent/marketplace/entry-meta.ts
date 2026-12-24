// Adapted from the OpenAgents launcher entry-meta.ts and categories.ts (MIT package).
import type { SetupPreset } from '@/lib/agent-capabilities-api'

export const categories = [
  ['all', 'All', []],
  ['coding', 'Coding', ['coding']],
  ['open-source', 'Open source', ['open-source']],
  ['cli', 'CLI', ['cli']],
  ['ide-extension', 'IDE extension', ['vscode', 'editor', 'ide-extension']],
  ['productivity', 'Productivity', ['productivity']],
  ['ai-tools', 'AI tools', ['ai-tools']],
  ['automation', 'Automation', ['automation']],
  ['devtools', 'Developer tools', ['devtools']],
] as const

export type Category = typeof categories[number][0]
export type MarketplaceSort = 'featured' | 'name'
export type MarketplaceView = 'grid' | 'list'
export type StatusFilter = 'all' | 'available' | 'installed'

export function titleOf(entry: SetupPreset) {
  return entry.marketplace?.label || entry.title
}

export function describeEntry(entry: SetupPreset) {
  return entry.marketplace?.description || entry.subtitle
}

export function runtimeOf(entry: SetupPreset) {
  return entry.marketplace?.dependencies[0] || entry.runtime_label
}

export function matchesSearch(entry: SetupPreset, query: string) {
  return [entry.id, titleOf(entry), describeEntry(entry), entry.subtitle,
    entry.marketplace?.vendor, ...entry.search_aliases, ...(entry.marketplace?.tags || [])]
    .some(text => text?.toLowerCase().includes(query))
}

export function matchesCategory(entry: SetupPreset, category: Category) {
  const tags = categories.find(([key]) => key === category)?.[2]
  return !tags?.length || tags.some(tag => entry.marketplace?.tags.includes(tag))
}

export function featuredOrder(a: SetupPreset, b: SetupPreset) {
  return Number(Boolean(b.marketplace?.featured)) - Number(Boolean(a.marketplace?.featured))
    || (a.marketplace?.order ?? 999) - (b.marketplace?.order ?? 999)
}

export function isAvailable(entry: SetupPreset) {
  return entry.state !== 'support_pending'
}

export function statusOf(entry: SetupPreset) {
  if (entry.reason_code === 'project_attachment_required') return 'Project attachment required'
  if (entry.reason_code === 'pdo-shared') return 'Shared with projects'
  if (entry.reason_code === 'pdo-not-shared') return 'Not shared'
  if (entry.reason_code === 'pdo-coming-soon') return 'Coming soon'
  switch (entry.state) {
    case 'detected': return 'Installed'
    case 'install_required': return 'Not installed'
    case 'connect_account': return 'Connect account'
    case 'choose_model': return 'Connection available'
    default: return 'Setup unavailable'
  }
}
