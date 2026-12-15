import { pdoJson } from '@/lib/pdo-api'

export type RepositorySummary = {
  id: string
  full_name: string
  git_provider: string
  is_public: boolean
  main_branch: string | null
}

export type LocalFolderPickResponse = {
  path: string | null
  cancelled: boolean
}

export type BranchSummary = {
  name: string
  commit_sha: string
  protected: boolean
  last_push_date: string | null
}

export type SuggestedTask = {
  id: string
  title: string
  repo: string | null
  git_provider: string | null
  task_type: string
  issue_number: number | null
}

export type ConversationSummary = {
  id: string
  title: string
  project_id: string | null
  selected_repository: string | null
  selected_branch: string | null
  git_provider: string | null
  status: string
  url: string
  created_at: string
  updated_at: string
}

export type PageResult<T> = {
  items: T[]
  next_page_id: string | null
}

export type GitProvider = {
  id: string
  label: string
}

export type CreateConversationResponse = {
  conversation_id: string
  status: string
  url: string
  conversation: ConversationSummary
}

export type CreateConversationInput = {
  organization_public_id?: string
  require_project_binding?: boolean
  repository?: {
    name: string
    branch?: string
    gitProvider?: string
  }
  initial_message?: string
  project_id?: string | null
  projectId?: string | null
  suggested_task?: SuggestedTask
}

export type ProjectApiScope = {
  organizationPublicId: string
  projectPublicId: string
}

export const CLOUD_GIT_PROVIDERS: GitProvider[] = [
  {
    id: 'github',
    label: 'GitHub',
  },
]

function queryString(params: Record<string, string | undefined>) {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value) search.set(key, value)
  }
  return search.toString()
}

export function listRepositories({ provider, query }: { provider: string; query?: string }) {
  const search = queryString({ provider, query })
  return pdoJson<PageResult<RepositorySummary>>(`/api/git/repositories/search?${search}`)
}

export function listBranches({ provider, repository }: { provider: string; repository: string }) {
  const search = queryString({ provider, repository })
  return pdoJson<PageResult<BranchSummary>>(
    `/api/git/branches/search?${search}`
  )
}

export function listRecentConversations(
  limit = 10,
  options: { archived?: boolean; pageId?: string | null } | undefined,
  scope: ProjectApiScope,
) {
  const params = new URLSearchParams({ limit: String(limit) })
  if (options?.archived) {
    params.set('archived', 'true')
  }
  if (options?.pageId) {
    params.set('page_id', options.pageId)
  }
  const path = `/api/o/${encodeURIComponent(scope.organizationPublicId)}/projects/${encodeURIComponent(
    scope.projectPublicId,
  )}/conversations/recent`
  return pdoJson<PageResult<ConversationSummary>>(
    `${path}?${params.toString()}`
  )
}

function projectConversationPath(sessionHash: string, scope: ProjectApiScope) {
  return `/api/o/${encodeURIComponent(scope.organizationPublicId)}/projects/${encodeURIComponent(
    scope.projectPublicId,
  )}/conversations/${encodeURIComponent(sessionHash)}`
}

export function getConversation(sessionHash: string, scope: ProjectApiScope) {
  return pdoJson<ConversationSummary>(
    projectConversationPath(sessionHash, scope)
  )
}

export function patchConversation(
  sessionHash: string,
  patch: { archived?: boolean; project_id?: string | null; projectId?: string | null; title?: string },
  scope: ProjectApiScope,
) {
  return pdoJson<ConversationSummary>(
    projectConversationPath(sessionHash, scope),
    {
      method: 'PATCH',
      body: JSON.stringify(patch),
    },
  )
}

export function updateConversationTitle(
  sessionHash: string,
  title: string,
  scope: ProjectApiScope,
) {
  return patchConversation(sessionHash, { title }, scope)
}

export function setConversationArchived(
  sessionHash: string,
  archived: boolean,
  scope: ProjectApiScope,
) {
  return patchConversation(sessionHash, { archived }, scope)
}

export function moveConversationToProject(
  sessionHash: string,
  projectId: string | null,
  scope: ProjectApiScope,
) {
  return patchConversation(sessionHash, { project_id: projectId }, scope)
}

export function listSuggestedTasks() {
  return pdoJson<PageResult<SuggestedTask>>('/api/suggested-tasks')
}

export function createConversation(input: CreateConversationInput) {
  return pdoJson<CreateConversationResponse>('/api/conversations', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

export function pickLocalWorkingFolder() {
  return pdoJson<LocalFolderPickResponse>(
    '/api/local-runtime/local-repositories/pick-folder',
    { method: 'POST' },
  )
}
