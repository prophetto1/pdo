import type { ClientSessionScope } from '@/lib/session-scope'

export const SESSION_DOCK_FEATURES = [
  { label: 'Tasker', slug: 'tasker', tabId: 'tasker' },
  { label: 'Notes', slug: 'notes', tabId: 'notes' },
  { label: 'Image', slug: 'image', tabId: 'imageViewer' },
  { label: 'Flow', slug: 'flow', tabId: 'reactFlow' },
  { label: 'JSON', slug: 'json', tabId: 'jsonEditor' },
  { label: 'Browser', slug: 'browser', tabId: 'browser' },
  { label: 'Terminal', slug: 'terminal', tabId: 'terminal' },
] as const

export type SessionDockFeature = (typeof SESSION_DOCK_FEATURES)[number]
export type DockFeatureSlug = SessionDockFeature['slug']
export type DockTabId = SessionDockFeature['tabId']
export type SessionActivitySlug = 'chat' | DockFeatureSlug

export type SessionFeatureScope = Readonly<ClientSessionScope & {
  feature: DockFeatureSlug
}>

const featureBySlug = new Map<DockFeatureSlug, SessionDockFeature>(
  SESSION_DOCK_FEATURES.map((feature) => [feature.slug, feature]),
)
const featureByTab = new Map<DockTabId, SessionDockFeature>(
  SESSION_DOCK_FEATURES.map((feature) => [feature.tabId, feature]),
)

export function parseSessionActivity(value: string | null | undefined): SessionActivitySlug | null {
  const normalized = value?.trim()
  if (normalized === 'chat') return normalized
  return normalized && featureBySlug.has(normalized as DockFeatureSlug)
    ? normalized as DockFeatureSlug
    : null
}

export function isDockFeature(activity: SessionActivitySlug): activity is DockFeatureSlug {
  return activity !== 'chat'
}

export function dockFeatureForSlug(slug: DockFeatureSlug): SessionDockFeature {
  const feature = featureBySlug.get(slug)
  if (!feature) {
    throw new Error(`Unknown dock feature: ${slug}`)
  }
  return feature
}

export function dockFeatureForTab(tabId: DockTabId): SessionDockFeature {
  const feature = featureByTab.get(tabId)
  if (!feature) {
    throw new Error(`Unknown dock tab: ${tabId}`)
  }
  return feature
}

export function dockTabForFeature(slug: DockFeatureSlug): DockTabId {
  return dockFeatureForSlug(slug).tabId
}

export function dockSlugForTab(tabId: DockTabId): DockFeatureSlug {
  return dockFeatureForTab(tabId).slug
}

export function createSessionFeatureScope(
  scope: ClientSessionScope,
  feature: DockFeatureSlug,
): SessionFeatureScope {
  return Object.freeze({ ...scope, feature })
}

export function scopedDockWindowName(scope: ClientSessionScope): string {
  return [
    'pdo-dock',
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
  ]
    .join('-')
    .replace(/[^a-zA-Z0-9_-]/g, '-')
}
