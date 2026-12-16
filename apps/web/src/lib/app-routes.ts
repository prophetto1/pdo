import {
  organizationUrlSegment,
  projectUrlSegment,
  sessionUrlSegment,
} from '@/lib/route-segments'
import type { SessionActivitySlug } from '@/lib/session-activity-route'

export const ORGANIZATION_PROJECT_ROUTE_PATTERNS = {
  agentDetail: '/o/:organizationPublicId/p/:projectPublicId/agents/:agentPublicId',
  agents: '/o/:organizationPublicId/p/:projectPublicId/agents',
  agentsNew: '/o/:organizationPublicId/p/:projectPublicId/agents/new',
  chat: '/o/:organizationPublicId/p/:projectPublicId/session/:sessionHash/chat',
  sessionChat: '/o/:organizationPublicId/p/:projectPublicId/session/:sessionHash/chat/:chatHash',
  library: '/o/:organizationPublicId/p/:projectPublicId/library',
  libraryFileStores: '/o/:organizationPublicId/p/:projectPublicId/library/file-stores',
  libraryNew: '/o/:organizationPublicId/p/:projectPublicId/library/new',
  projectFiles: '/o/:organizationPublicId/p/:projectPublicId/project-files',
  projectSettings: '/o/:organizationPublicId/p/:projectPublicId/settings',
  skills: '/o/:organizationPublicId/p/:projectPublicId/skills',
  routines: '/o/:organizationPublicId/p/:projectPublicId/routines',
  issues: '/o/:organizationPublicId/p/:projectPublicId/issues',
  tasks: '/o/:organizationPublicId/p/:projectPublicId/tasks',
  task: '/o/:organizationPublicId/p/:projectPublicId/tasks/task/:taskId',
  knowledge: '/o/:organizationPublicId/p/:projectPublicId/knowledge',
  home: '/o/:organizationPublicId/home',
  organizationAgents: '/o/:organizationPublicId/agents',
  projects: '/o/:organizationPublicId/projects',
  projectsNew: '/o/:organizationPublicId/projects/new',
  projectRoot: '/o/:organizationPublicId/p/:projectPublicId',
  recent: '/o/:organizationPublicId/p/:projectPublicId/recent',
  repositories: '/o/:organizationPublicId/p/:projectPublicId/repositories',
  legacyChat: '/o/:organizationPublicId/p/:projectPublicId/chat/:sessionHash',
  session: '/o/:organizationPublicId/p/:projectPublicId/session/:sessionHash',
  sessionActivity: '/o/:organizationPublicId/p/:projectPublicId/session/:sessionHash/:activity',
  settings: '/o/:organizationPublicId/settings',
  settingsOverview: '/o/:organizationPublicId/settings/overview',
  settingsAiCatalog: '/o/:organizationPublicId/settings/ai-catalog',
  settingsHarnesses: '/o/:organizationPublicId/settings/harnesses',
  settingsProviders: '/o/:organizationPublicId/settings/providers',
  settingsModels: '/o/:organizationPublicId/settings/models',
  settingsServiceRoles: '/o/:organizationPublicId/settings/service-roles',
  settingsVoice: '/o/:organizationPublicId/settings/voice',
  settingsVoiceLibrary: '/o/:organizationPublicId/settings/voice-library',
} as const

export const LEGACY_WORKSPACE_ROUTE_PATTERNS = {
  agentDetail: '/w/:organizationPublicId/agents/:agentPublicId',
  agents: '/w/:organizationPublicId/agents',
  agentsNew: '/w/:organizationPublicId/agents/new',
  chat: '/w/:organizationPublicId/chat/:sessionHash',
  chatShort: '/w/:organizationPublicId/s/:sessionHash',
  library: '/w/:organizationPublicId/library',
  libraryFileStores: '/w/:organizationPublicId/library/file-stores',
  libraryNew: '/w/:organizationPublicId/library/new',
  projects: '/w/:organizationPublicId/projects',
  projectsNew: '/w/:organizationPublicId/projects/new',
  recent: '/w/:organizationPublicId/recent',
  repositories: '/w/:organizationPublicId/repositories',
  session: '/w/:organizationPublicId/sessions/:sessionHash',
} as const

export const APP_ROUTES = {
  account: '/account',
  agents: '/agents',
  agentsNew: '/agents/new',
  authComplete: '/auth/complete',
  home: '/home',
  library: '/library',
  libraryFileStores: '/library/file-stores',
  libraryNew: '/library/new',
  localEnvironment: '/local-environment',
  login: '/login',
  organizationUnavailable: '/organization-unavailable',
  projects: '/projects',
  projectsNew: '/projects/new',
  recent: '/recent',
  recoverPassword: '/recover-password',
  search: '/search',
  signup: '/signup',
  workbenchHelper: '/workbench',
} as const

function encodeSegment(value: string) {
  return encodeURIComponent(value)
}

function organizationBaseRoute(organizationPublicId: string) {
  return `/o/${encodeSegment(organizationUrlSegment(organizationPublicId))}`
}

function projectBaseRoute(input: {
  organizationPublicId: string
  projectPublicId: string
}) {
  return `${organizationBaseRoute(input.organizationPublicId)}/p/${encodeSegment(
    projectUrlSegment(input.projectPublicId),
  )}`
}

type ProjectRouteScope = {
  organizationPublicId: string
  projectPublicId: string
}

export function projectAgentsRoute(scope: ProjectRouteScope) {
  return `${projectBaseRoute(scope)}/agents`
}

export function projectAgentCreateRoute(scope: ProjectRouteScope) {
  return `${projectAgentsRoute(scope)}/new`
}

export function projectAgentDetailRoute({
  agentPublicId,
  ...scope
}: ProjectRouteScope & { agentPublicId: string }) {
  return `${projectAgentsRoute(scope)}/${encodeSegment(agentPublicId)}`
}

export function projectLibraryRoute({
  action,
  category,
  ...scope
}: ProjectRouteScope & {
  action?: 'upload' | null
  category?: 'all' | 'files' | 'artifacts' | null
}) {
  const route = `${projectBaseRoute(scope)}/library`
  const params = new URLSearchParams()
  if (category && category !== 'all') params.set('category', category)
  if (action) params.set('action', action)
  const query = params.toString()
  return query ? `${route}?${query}` : route
}

export function projectProjectFilesRoute({
  action,
  category,
  view,
  ...scope
}: ProjectRouteScope & {
  action?: 'upload' | null
  category?: 'all' | 'files' | 'artifacts' | null
  view?: 'cards' | 'table' | null
}) {
  const route = `${projectBaseRoute(scope)}/project-files`
  const params = new URLSearchParams()
  if (category && category !== 'files') params.set('category', category)
  if (view === 'table') params.set('view', 'table')
  if (action) params.set('action', action)
  const query = params.toString()
  return query ? `${route}?${query}` : route
}

export function projectLibraryFileStoresRoute(scope: ProjectRouteScope) {
  return `${projectLibraryRoute(scope)}/file-stores`
}

export function projectSkillsRoute(scope: ProjectRouteScope) {
  return `${projectBaseRoute(scope)}/skills`
}

export function projectRoutinesRoute(scope: ProjectRouteScope) {
  return `${projectBaseRoute(scope)}/routines`
}

export function projectIssuesRoute(scope: ProjectRouteScope) {
  return `${projectBaseRoute(scope)}/issues`
}

export function projectTasksRoute(scope: ProjectRouteScope) {
  return `${projectBaseRoute(scope)}/tasks`
}

export function projectKnowledgeRoute(scope: ProjectRouteScope) {
  return `${projectBaseRoute(scope)}/knowledge`
}

export function projectLibraryNewRoute(scope: ProjectRouteScope) {
  return projectLibraryRoute({ ...scope, action: 'upload' })
}

export function organizationHomeRoute({
  organizationPublicId,
}: {
  organizationPublicId: string
}) {
  return organizationBaseRoute(organizationPublicId) + '/home'
}

export function organizationAgentsRoute({ organizationPublicId }: { organizationPublicId: string }) {
  return `${organizationBaseRoute(organizationPublicId)}/agents`
}

export function organizationProjectsRoute({
  organizationPublicId,
}: {
  organizationPublicId: string
}) {
  return `${organizationBaseRoute(organizationPublicId)}/projects`
}

export function organizationProjectCreateRoute({
  organizationPublicId,
}: {
  organizationPublicId: string
}) {
  return `${organizationProjectsRoute({ organizationPublicId })}/new`
}

export function projectRecentRoute(scope: ProjectRouteScope) {
  return `${projectBaseRoute(scope)}/recent`
}

export function projectSettingsRoute(scope: ProjectRouteScope) {
  return `${projectBaseRoute(scope)}/settings`
}

export const projectPageRoutes = {
  settings: projectSettingsRoute,
  library: projectLibraryRoute,
  projectFiles: projectProjectFilesRoute,
  threads: projectRecentRoute,
  routines: projectRoutinesRoute,
  issues: projectIssuesRoute,
  tasks: projectTasksRoute,
  knowledge: projectKnowledgeRoute,
  agents: projectAgentsRoute,
  skills: projectSkillsRoute,
}

export function projectRepositoriesRoute(scope: ProjectRouteScope) {
  return `${projectBaseRoute(scope)}/repositories`
}

export function organizationSettingsRoute({
  organizationPublicId,
}: {
  organizationPublicId: string
}) {
  return `${organizationBaseRoute(organizationPublicId)}/settings`
}

export function organizationSettingsProvidersRoute(input: {
  organizationPublicId: string
}) {
  return `${organizationSettingsRoute(input)}/providers`
}

export function organizationSettingsModelsRoute(input: {
  organizationPublicId: string
}) {
  return `${organizationSettingsRoute(input)}/models`
}

export function organizationSettingsOverviewRoute(input: {
  organizationPublicId: string
}) {
  return `${organizationSettingsRoute(input)}/overview`
}

export function organizationSettingsAiCatalogRoute(input: {
  organizationPublicId: string
}) {
  return `${organizationSettingsRoute(input)}/ai-catalog`
}

export function organizationSettingsHarnessesRoute(input: {
  organizationPublicId: string
}) {
  return `${organizationSettingsRoute(input)}/harnesses`
}

export function organizationSettingsServiceRolesRoute(input: {
  organizationPublicId: string
}) {
  return `${organizationSettingsRoute(input)}/service-roles`
}

export function organizationSettingsVoiceRoute(input: {
  organizationPublicId: string
}) {
  return `${organizationSettingsRoute(input)}/voice`
}

export function organizationSettingsVoiceLibraryRoute(input: {
  organizationPublicId: string
}) {
  return `${organizationSettingsRoute(input)}/voice-library`
}

export function projectSessionActivityRoute({
  activity,
  sessionHash,
  ...scope
}: ProjectRouteScope & { activity: SessionActivitySlug; sessionHash: string }) {
  return `${projectBaseRoute(scope)}/session/${encodeSegment(
    sessionUrlSegment(sessionHash),
  )}/${encodeSegment(activity)}`
}

export function projectSessionRoute(input: ProjectRouteScope & { sessionHash: string }) {
  return projectSessionActivityRoute({ ...input, activity: 'chat' })
}

export function projectSessionChatRoute({
  chatHash,
  sessionHash,
  ...scope
}: ProjectRouteScope & { chatHash: string; sessionHash: string }) {
  const canonicalChatHash = chatHash.trim()
  if (!canonicalChatHash) {
    throw new Error('chatHash is required for a project session chat route')
  }
  return `${projectBaseRoute(scope)}/session/${encodeSegment(
    sessionUrlSegment(sessionHash),
  )}/chat/${encodeSegment(canonicalChatHash)}`
}

/** Compatibility name for callers that open the chat activity of a session. */
export function projectChatRoute(input: ProjectRouteScope & { sessionHash: string }) {
  return projectSessionRoute(input)
}
