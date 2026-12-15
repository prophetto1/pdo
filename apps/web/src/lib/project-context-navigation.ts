import { aiSettingsOrigin, readAiSettingsOrigin } from './admin-ai-routes.ts'
import { canonicalOrganizationPublicId, canonicalProjectPublicId } from './route-segments.ts'

export const projectContextDestinations = ['library', 'projectFiles', 'threads', 'routines', 'issues', 'knowledge', 'agents', 'skills'] as const
export const PROJECT_THREADS_PARAM = 'threads'
export type ProjectPage = (typeof projectContextDestinations)[number] | 'settings' | 'tasks'
export function projectNavigationDestinations(tasksEnabled: boolean): readonly Exclude<ProjectPage, 'settings'>[] {
  if (!tasksEnabled) return projectContextDestinations
  return projectContextDestinations.flatMap((item) => item === 'issues' ? [item, 'tasks'] as const : [item])
}
type Scope = { organizationPublicId: string; projectPublicId: string }

/** Only a recognized conversation in this exact project can supply a return or a file tool. */
export function projectThreadReturn(scope: Scope, pathname: string, search: string, accountReturn?: string | null) {
  const current = aiSettingsOrigin(pathname)
  const carried = readAiSettingsOrigin(search)
  const fallback = accountReturn ? aiSettingsOrigin(accountReturn.split(/[?#]/)[0]) : null
  const org = canonicalOrganizationPublicId(scope.organizationPublicId)
  const project = canonicalProjectPublicId(scope.projectPublicId)
  return [current, carried, fallback].find((item) =>
    item?.kind === 'chat' && item.organizationPublicId === org && item.projectPublicId === project,
  )?.href ?? null
}

export function withThreadReturn(href: string, thread: string | null) {
  if (!thread) return href
  const [path, query = ''] = href.split('?')
  const search = new URLSearchParams(query)
  search.set('from', thread)
  return `${path}?${search}`
}

export function withProjectThreads(thread: string) {
  return `${thread}?${new URLSearchParams({ [PROJECT_THREADS_PARAM]: '1' })}`
}
