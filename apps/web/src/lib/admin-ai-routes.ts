import { canonicalOrganizationPublicId, canonicalProjectPublicId, canonicalSessionHash } from './route-segments.ts'

export const ADMIN_AI_ROUTE_SEGMENTS = {
  ai: 'ai',
  catalog: 'catalog',
  harnesses: 'harnesses',
  overview: 'overview',
  serviceRoles: 'service-roles',
  voiceLibrary: 'voice-library',
} as const

const adminRoot = '/admin'
const adminAiRoot = `${adminRoot}/${ADMIN_AI_ROUTE_SEGMENTS.ai}`

export const ADMIN_AI_ROUTES = {
  root: adminRoot,
  aiRoot: adminAiRoot,
  overview: `${adminAiRoot}/${ADMIN_AI_ROUTE_SEGMENTS.overview}`,
  catalog: `${adminAiRoot}/${ADMIN_AI_ROUTE_SEGMENTS.catalog}`,
  harnesses: `${adminAiRoot}/${ADMIN_AI_ROUTE_SEGMENTS.harnesses}`,
  serviceRoles: `${adminAiRoot}/${ADMIN_AI_ROUTE_SEGMENTS.serviceRoles}`,
  voiceLibrary: `${adminAiRoot}/${ADMIN_AI_ROUTE_SEGMENTS.voiceLibrary}`,
} as const

export const ADMIN_AI_NAV_SECTIONS = [
  { href: ADMIN_AI_ROUTES.overview, id: 'overview', label: 'Overview' },
  { href: ADMIN_AI_ROUTES.catalog, id: 'ai-catalog', label: 'Models & connections' },
  { href: ADMIN_AI_ROUTES.harnesses, id: 'harnesses', label: 'Runtimes' },
  { href: ADMIN_AI_ROUTES.serviceRoles, id: 'service-roles', label: 'Service Roles' },
  { href: ADMIN_AI_ROUTES.voiceLibrary, id: 'voice-library', label: 'Voice Library' },
] as const

export type AdminAiSection = (typeof ADMIN_AI_NAV_SECTIONS)[number]
export type AdminAiSectionId = AdminAiSection['id']

function normalizePathname(pathname: string) {
  const trimmed = pathname.trim()
  return trimmed.length > 1 ? trimmed.replace(/\/+$/, '') : trimmed
}

export function isAdminAiIndex(pathname: string) {
  const canonical = normalizePathname(pathname)
  return canonical === ADMIN_AI_ROUTES.root || canonical === ADMIN_AI_ROUTES.aiRoot
}

export function currentAdminAiSection(pathname: string): AdminAiSection | null {
  const canonical = normalizePathname(pathname)
  return ADMIN_AI_NAV_SECTIONS.find((section) => (
    canonical === section.href || canonical.startsWith(`${section.href}/`)
  )) ?? null
}

export type AiSettingsOrigin = {
  organizationPublicId: string
  href: string
} & (
  | { kind: 'projects'; projectPublicId?: never }
  | { kind: 'library' | 'projectFiles' | 'chat' | 'threads' | 'agents' | 'skills'; projectPublicId: string }
)

function safeRouteSegment(part: string) {
  return /^[\w.~-]+$/.test(part) && part !== '.' && part !== '..'
}

/** Accept only known workspace and project pages. A return must never reopen an upload or tool. */
export function aiSettingsOrigin(pathname: string, search = ''): AiSettingsOrigin | null {
  const parts = pathname.replace(/\/+$/, '').split('/')
  if (parts[0] !== '' || parts[1] !== 'o') return null
  if (!parts.slice(1).every(safeRouteSegment)) return null
  const organizationPublicId = canonicalOrganizationPublicId(parts[2] ?? '')
  if (!safeRouteSegment(organizationPublicId)) return null
  if (parts.length === 4 && (parts[3] === 'home' || parts[3] === 'projects')) {
    return { kind: 'projects', organizationPublicId, href: `/o/${organizationPublicId}/projects` }
  }
  if (parts[3] !== 'p') return null
  const projectPublicId = canonicalProjectPublicId(parts[4] ?? '')
  if (!safeRouteSegment(projectPublicId)) return null
  const prefix = `/o/${organizationPublicId}/p/${projectPublicId}`
  const source = new URLSearchParams(search)
  if (parts.length === 6 && parts[5] === 'recent') {
    return { kind: 'threads', organizationPublicId, projectPublicId, href: `${prefix}/recent` }
  }
  if (parts.length === 6 && parts[5] === 'agents') {
    const sections = source.getAll('customizations')
    const section = sections.length === 1 && /^[a-z-]+$/.test(sections[0]) ? sections[0] : null
    return {
      kind: section === 'skills' ? 'skills' : 'agents',
      organizationPublicId,
      projectPublicId,
      href: `${prefix}/agents${section ? `?${new URLSearchParams({ customizations: section })}` : ''}`,
    }
  }
  if (parts[5] === 'library' && (parts.length === 6 || (parts.length === 7 && ['file-stores', 'new'].includes(parts[6])))) {
    const selection = new URLSearchParams()
    const categories = source.getAll('category')
    if (categories.length === 1 && ['all', 'files', 'artifacts'].includes(categories[0])) selection.set('category', categories[0])
    const views = source.getAll('view')
    if (views.length === 1 && ['table', 'cards'].includes(views[0])) selection.set('view', views[0])
    const suffix = parts[6] === 'file-stores' ? '/file-stores' : selection.size ? `?${selection}` : ''
    return { kind: 'library', organizationPublicId, projectPublicId, href: `${prefix}/library${suffix}` }
  }
  if (parts[5] === 'project-files' && parts.length === 6) {
    const selection = new URLSearchParams()
    const categories = source.getAll('category')
    if (categories.length === 1 && ['all', 'files', 'artifacts'].includes(categories[0])) selection.set('category', categories[0])
    const views = source.getAll('view')
    if (views.length === 1 && ['table', 'cards'].includes(views[0])) selection.set('view', views[0])
    return { kind: 'projectFiles', organizationPublicId, projectPublicId, href: `${prefix}/project-files${selection.size ? `?${selection}` : ''}` }
  }
  if (parts[5] === 'session' && parts[7] === 'chat' && (parts.length === 8 || parts.length === 9)) {
    const session = canonicalSessionHash(parts[6])
    if (!safeRouteSegment(session)) return null
    return { kind: 'chat', organizationPublicId, projectPublicId, href: `${prefix}/session/${session}/${parts.slice(7).join('/')}` }
  }
  return null
}

export function readAiSettingsOrigin(search: string) {
  const values = new URLSearchParams(search).getAll('from')
  if (values.length !== 1 || values[0].includes('#')) return null
  const index = values[0].indexOf('?')
  return index < 0 ? aiSettingsOrigin(values[0]) : aiSettingsOrigin(values[0].slice(0, index), values[0].slice(index + 1))
}

export function aiSettingsHref(section: string, origin: AiSettingsOrigin | null) {
  return origin ? `${section}?${new URLSearchParams({ from: origin.href })}` : section
}

export function threadAiSettingsSection(setup: string | null): AdminAiSection | null {
  if (!setup) return null
  return ADMIN_AI_NAV_SECTIONS.find(({ href }) => href === `${adminAiRoot}/${setup}`) ?? null
}

export function threadAiSettingsHref(pathname: string, search: string, section: string) {
  const params = new URLSearchParams(search)
  params.set('setup', section.slice(adminAiRoot.length + 1))
  return `${pathname}?${params}`
}

const returnLabels: Record<AiSettingsOrigin['kind'], string> = {
  projects: 'Back to Projects',
  library: 'Back to File Explorer',
  projectFiles: 'Back to Project Files',
  chat: 'Back to chat',
  threads: 'Back to Threads',
  agents: 'Back to Agents',
  skills: 'Back to Skills',
}

export function aiSettingsReturn(origin: AiSettingsOrigin | null) {
  if (!origin) return { href: '/projects', label: 'Back to Projects' }
  return { href: origin.href, label: returnLabels[origin.kind] }
}
