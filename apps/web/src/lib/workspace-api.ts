import { PdoApiError, pdoFetch, pdoJson, structuredErrorMessage } from '@/lib/pdo-api'
import { readWorkspaceTreeResponse, type WorkspaceTreeProgress } from '@/lib/workspace-tree-stream'
import {
  sessionRouteSegments,
  type ClientSessionScope,
} from '@/lib/session-scope'

export type WorkspaceChange = {
  path: string
  status: 'added' | 'modified' | 'deleted'
  additions: number
  deletions: number
}

export type WorkspaceAuthorityFields = {
  repository_public_id: string
  repository_attachment_public_id: string
}

export type WorkspaceTree = WorkspaceAuthorityFields & {
  root: string
  files: string[]
  directories: string[]
  truncated: boolean
}

export type WorkspaceChanges = WorkspaceAuthorityFields & {
  root: string
  changes: WorkspaceChange[]
}

export type WorkspaceFilePayload = WorkspaceAuthorityFields & {
  path: string
  content: string
  revision: string
  size: number
}

export type WorkspaceDiff = WorkspaceAuthorityFields & {
  path: string
  original: string
  modified: string
  status: 'added' | 'modified' | 'deleted' | string
}

export type WorkspaceRecoveryItem = {
  kind: 'save_transaction' | 'import_staging'
  recovery_id: string
  path: string
  state: 'recovery_required' | 'cleanup_required'
  intended_revision: string
  current_revision?: string | null
  original_revision?: string
}

export type WorkspaceMutationCapabilities = WorkspaceAuthorityFields & {
  mutation: {
    state: 'available' | 'unavailable' | 'recovery_required' | 'cleanup_required'
    adapter?: 'windows-local-v1'
    reason?: string
    max_text_bytes?: 524288
    max_import_bytes?: 52428800
    max_import_files?: 100
    recovery_items: WorkspaceRecoveryItem[]
  }
}

export type WorkspaceMutationResult = WorkspaceAuthorityFields & {
  path?: string
  kind?: 'file' | 'directory' | 'save_transaction' | 'import_staging'
  content?: string
  revision?: string
  size?: number
  recovery_cleanup_required?: boolean
  recovery_id?: string
  recovery_resolved?: boolean
  state?: 'recovery_required' | 'cleanup_required'
  intended_revision?: string
  current_revision?: string | null
  original_revision?: string
  current?: WorkspaceFilePayload | null
  current_error?: string
}

export type WorkspaceDiffLine = {
  kind: 'context' | 'add' | 'delete'
  oldLine: number | null
  newLine: number | null
  content: string
}

export type WorkspaceDiffHunk = {
  oldStart: number
  oldLines: number
  newStart: number
  newLines: number
  section?: string | null
  lines: WorkspaceDiffLine[]
}

export type WorkspaceDiffFile = WorkspaceChange & {
  binary: boolean
  tooLarge: boolean
  hunks: WorkspaceDiffHunk[]
}

export type WorkspaceDiffDocument = {
  root: string
  baseRef: string
  compareRef: string
  contextLines: number
  interHunkContext: number
  files: WorkspaceDiffFile[]
}

export function projectWorkspaceApiPath(
  scope: ClientSessionScope,
  resource: 'capabilities' | 'changes' | 'diff' | 'directory' | 'file' | 'import' | 'tree'
    | `recovery/${string}`,
) {
  const segments = sessionRouteSegments(scope)
  return (
    `/api/o/${segments.organizationPublicId}/projects/${segments.projectPublicId}`
    + `/conversations/${segments.sessionHash}/workspace/${resource}`
  )
}

export function getProjectWorkspaceCapabilities(
  scope: ClientSessionScope,
  signal?: AbortSignal,
) {
  return pdoJson<WorkspaceMutationCapabilities>(
    projectWorkspaceApiPath(scope, 'capabilities'),
    { signal },
  )
}

export async function getProjectWorkspaceTree(
  scope: ClientSessionScope,
  signal?: AbortSignal,
  onProgress?: (value: WorkspaceTreeProgress) => void,
): Promise<WorkspaceTree> {
  const response = await pdoFetch(projectWorkspaceApiPath(scope, 'tree'), {
    signal, headers: { Accept: 'application/x-ndjson' },
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    const detail = payload?.detail ?? payload?.error
    throw new PdoApiError(structuredErrorMessage(detail) ?? 'Repository tree could not be loaded.',
      response.status, typeof detail?.code === 'string' ? detail.code : undefined)
  }
  return readWorkspaceTreeResponse(response, { signal, onProgress })
}

export function getProjectWorkspaceChanges(scope: ClientSessionScope, signal?: AbortSignal) {
  return pdoJson<WorkspaceChanges>(projectWorkspaceApiPath(scope, 'changes'), { signal })
}

export function getProjectWorkspaceFile(
  scope: ClientSessionScope,
  path: string,
  signal?: AbortSignal,
) {
  return pdoJson<WorkspaceFilePayload>(
    `${projectWorkspaceApiPath(scope, 'file')}?path=${encodeURIComponent(path)}`,
    { signal },
  )
}

export function getProjectWorkspaceDiff(
  scope: ClientSessionScope,
  path: string,
  signal?: AbortSignal,
) {
  return pdoJson<WorkspaceDiff>(
    `${projectWorkspaceApiPath(scope, 'diff')}?path=${encodeURIComponent(path)}`,
    { signal },
  )
}

export function createProjectWorkspaceFile(
  scope: ClientSessionScope,
  input: WorkspaceAuthorityFields & { parent: string; name: string },
) {
  return pdoJson<WorkspaceMutationResult>(projectWorkspaceApiPath(scope, 'file'), {
    body: JSON.stringify(input),
    method: 'POST',
  })
}

export function createProjectWorkspaceDirectory(
  scope: ClientSessionScope,
  input: WorkspaceAuthorityFields & { parent: string; name: string },
) {
  return pdoJson<WorkspaceMutationResult>(projectWorkspaceApiPath(scope, 'directory'), {
    body: JSON.stringify(input),
    method: 'POST',
  })
}

export function saveProjectWorkspaceFile(
  scope: ClientSessionScope,
  input: WorkspaceAuthorityFields & {
    path: string
    content: string
    expected_revision: string
  },
) {
  return pdoJson<WorkspaceMutationResult>(projectWorkspaceApiPath(scope, 'file'), {
    body: JSON.stringify(input),
    method: 'PUT',
  })
}

export function importProjectWorkspaceFile(
  scope: ClientSessionScope,
  input: WorkspaceAuthorityFields & {
    parent: string
    name: string
    file: File
    signal?: AbortSignal
  },
) {
  const query = new URLSearchParams({
    name: input.name,
    parent: input.parent,
    repository_attachment_public_id: input.repository_attachment_public_id,
    repository_public_id: input.repository_public_id,
  })
  return pdoJson<WorkspaceMutationResult>(
    `${projectWorkspaceApiPath(scope, 'import')}?${query.toString()}`,
    {
      body: input.file,
      headers: { 'Content-Type': 'application/octet-stream' },
      method: 'POST',
      signal: input.signal ?? AbortSignal.timeout(5 * 60 * 1000),
    },
  )
}

export function getProjectWorkspaceRecovery(
  scope: ClientSessionScope,
  recoveryId: string,
) {
  return pdoJson<WorkspaceMutationResult>(
    projectWorkspaceApiPath(scope, `recovery/${encodeURIComponent(recoveryId)}`),
  )
}

export function restoreProjectWorkspaceRecovery(
  scope: ClientSessionScope,
  recoveryId: string,
  authority: WorkspaceAuthorityFields,
) {
  const query = new URLSearchParams(authority)
  return pdoJson<WorkspaceMutationResult>(
    `${projectWorkspaceApiPath(scope, `recovery/${encodeURIComponent(recoveryId)}/restore`)}?${query}`,
    { method: 'POST' },
  )
}

export function keepCurrentProjectWorkspaceRecovery(
  scope: ClientSessionScope,
  recoveryId: string,
  expectedCurrentRevision: string,
  authority: WorkspaceAuthorityFields,
) {
  return pdoJson<WorkspaceMutationResult>(
    projectWorkspaceApiPath(scope, `recovery/${encodeURIComponent(recoveryId)}/keep-current`),
    {
      body: JSON.stringify({
        ...authority,
        expected_current_revision: expectedCurrentRevision,
      }),
      method: 'POST',
    },
  )
}

export function cleanupProjectWorkspaceRecovery(
  scope: ClientSessionScope,
  recoveryId: string,
  expectedCurrentRevision: string | undefined,
  authority: WorkspaceAuthorityFields,
) {
  return pdoJson<WorkspaceMutationResult>(
    projectWorkspaceApiPath(scope, `recovery/${encodeURIComponent(recoveryId)}/cleanup`),
    {
      body: JSON.stringify({
        ...authority,
        expected_current_revision: expectedCurrentRevision,
      }),
      method: 'POST',
    },
  )
}

type ProjectFilesScope = {
  organizationPublicId: string
  projectPublicId: string
}

export type ProjectWorkspaceAuthorityFields = {
  repository_public_id: string
  project_repository_binding_id: string
  repository_attachment_public_id?: string | null
}

export type ProjectWorkspaceTree = ProjectWorkspaceAuthorityFields & {
  root: string
  files: string[]
  directories: string[]
  truncated: boolean
}

export type ProjectWorkspaceChanges = ProjectWorkspaceAuthorityFields & {
  root: string
  changes: WorkspaceChange[]
}

export type ProjectWorkspaceFile = ProjectWorkspaceAuthorityFields & {
  path: string
  content: string
  revision: string
  size: number
}

export type ProjectWorkspaceDiff = ProjectWorkspaceAuthorityFields & {
  path: string
  original: string
  modified: string
  status: string
}

export type ProjectWorkspaceMutationCapabilities = ProjectWorkspaceAuthorityFields & {
  mutation: {
    state: 'available' | 'unavailable' | 'recovery_required' | 'cleanup_required'
    adapter?: string
    reason?: string
    max_text_bytes?: number
    max_import_bytes?: number
    max_import_files?: number
    supports_rename?: boolean
    supports_delete?: boolean
    supports_recursive_delete?: boolean
    recovery_items: unknown[]
  }
}

export type ProjectWorkspaceMutationResult = ProjectWorkspaceAuthorityFields & {
  path?: string
  new_path?: string
  kind?: 'file' | 'directory' | string
  revision?: string
  size?: number
  recovery_cleanup_required?: boolean
  recovery_id?: string
}

export type ProjectWorkspaceMutationAuthority = Pick<
  ProjectWorkspaceAuthorityFields,
  'repository_public_id' | 'project_repository_binding_id'
>

function projectFilesWorkspaceApiPath(scope: ProjectFilesScope, resource: string) {
  return (
    `/api/o/${encodeURIComponent(scope.organizationPublicId)}`
    + `/projects/${encodeURIComponent(scope.projectPublicId)}`
    + `/workspace/${resource}`
  )
}

/** Read the project working tree without requiring a conversation or thread. */
export function getProjectFilesTree(scope: ProjectFilesScope, signal?: AbortSignal) {
  return pdoJson<ProjectWorkspaceTree>(projectFilesWorkspaceApiPath(scope, 'tree'), { signal })
}

export function getProjectFilesChanges(scope: ProjectFilesScope, signal?: AbortSignal) {
  return pdoJson<ProjectWorkspaceChanges>(projectFilesWorkspaceApiPath(scope, 'changes'), { signal })
}

export function getProjectFilesFile(
  scope: ProjectFilesScope,
  path: string,
  signal?: AbortSignal,
) {
  return pdoJson<ProjectWorkspaceFile>(
    `${projectFilesWorkspaceApiPath(scope, 'file')}?path=${encodeURIComponent(path)}`,
    { signal },
  )
}

export function getProjectFilesDiff(
  scope: ProjectFilesScope,
  path: string,
  signal?: AbortSignal,
) {
  return pdoJson<ProjectWorkspaceDiff>(
    `${projectFilesWorkspaceApiPath(scope, 'diff')}?path=${encodeURIComponent(path)}`,
    { signal },
  )
}

export function getProjectFilesCapabilities(scope: ProjectFilesScope, signal?: AbortSignal) {
  return pdoJson<ProjectWorkspaceMutationCapabilities>(
    projectFilesWorkspaceApiPath(scope, 'capabilities'),
    { signal },
  )
}

export function createProjectFile(
  scope: ProjectFilesScope,
  authority: ProjectWorkspaceMutationAuthority,
  input: { parent: string; name: string },
) {
  return pdoJson<ProjectWorkspaceMutationResult>(projectFilesWorkspaceApiPath(scope, 'file'), {
    body: JSON.stringify({ ...authority, ...input }),
    method: 'POST',
  })
}

export function createProjectDirectory(
  scope: ProjectFilesScope,
  authority: ProjectWorkspaceMutationAuthority,
  input: { parent: string; name: string },
) {
  return pdoJson<ProjectWorkspaceMutationResult>(projectFilesWorkspaceApiPath(scope, 'directory'), {
    body: JSON.stringify({ ...authority, ...input }),
    method: 'POST',
  })
}

export function saveProjectFile(
  scope: ProjectFilesScope,
  authority: ProjectWorkspaceMutationAuthority,
  input: { path: string; content: string; expected_revision: string },
) {
  return pdoJson<ProjectWorkspaceMutationResult>(projectFilesWorkspaceApiPath(scope, 'file'), {
    body: JSON.stringify({ ...authority, ...input }),
    method: 'PUT',
  })
}

export function renameProjectEntry(
  scope: ProjectFilesScope,
  authority: ProjectWorkspaceMutationAuthority,
  input: { path: string; new_name: string; expected_revision?: string },
) {
  return pdoJson<ProjectWorkspaceMutationResult>(projectFilesWorkspaceApiPath(scope, 'entry'), {
    body: JSON.stringify({ ...authority, ...input }),
    method: 'PATCH',
  })
}

export function deleteProjectEntry(
  scope: ProjectFilesScope,
  authority: ProjectWorkspaceMutationAuthority,
  input: { path: string; expected_revision?: string },
) {
  return pdoJson<ProjectWorkspaceMutationResult>(projectFilesWorkspaceApiPath(scope, 'entry'), {
    body: JSON.stringify({ ...authority, ...input }),
    method: 'DELETE',
  })
}

export function importProjectFile(
  scope: ProjectFilesScope,
  authority: ProjectWorkspaceMutationAuthority,
  input: { parent: string; name: string; file: File; signal?: AbortSignal },
) {
  const query = new URLSearchParams({
    name: input.name,
    parent: input.parent,
    project_repository_binding_id: authority.project_repository_binding_id,
    repository_public_id: authority.repository_public_id,
  })
  return pdoJson<ProjectWorkspaceMutationResult>(
    `${projectFilesWorkspaceApiPath(scope, 'import')}?${query.toString()}`,
    {
      body: input.file,
      headers: { 'Content-Type': 'application/octet-stream' },
      method: 'POST',
      signal: input.signal ?? AbortSignal.timeout(5 * 60 * 1000),
    },
  )
}

export function getWorkspaceTree() {
  return pdoJson<WorkspaceTree>('/api/workspace/tree')
}

export function getWorkspaceChanges() {
  return pdoJson<WorkspaceChanges>('/api/workspace/changes')
}

export function getWorkspaceFile(path: string) {
  return pdoJson<WorkspaceFilePayload>(
    `/api/workspace/file?path=${encodeURIComponent(path)}`
  )
}

export function getWorkspaceDiff(path: string) {
  return pdoJson<WorkspaceDiff>(`/api/workspace/diff?path=${encodeURIComponent(path)}`)
}

export function getWorkspaceDiffDocument({
  context = 3,
  interHunkContext = 0,
}: {
  context?: number
  interHunkContext?: number
} = {}) {
  const params = new URLSearchParams({
    context: String(context),
    interHunkContext: String(interHunkContext),
  })
  return pdoJson<WorkspaceDiffDocument>(`/api/workspace/diff-document?${params}`)
}

export function saveWorkspaceFile(path: string, content: string) {
  return pdoJson<{ ok: boolean; path: string }>('/api/workspace/file', {
    body: JSON.stringify({ content, path }),
    method: 'PUT',
  })
}

const MONACO_LANGUAGES: Record<string, string> = {
  css: 'css',
  html: 'html',
  js: 'javascript',
  json: 'json',
  jsx: 'javascript',
  md: 'markdown',
  mdx: 'markdown',
  mjs: 'javascript',
  py: 'python',
  sh: 'shell',
  toml: 'ini',
  ts: 'typescript',
  tsx: 'typescript',
  yaml: 'yaml',
  yml: 'yaml',
}

export function monacoLanguageForPath(path: string) {
  const extension = path.split('.').pop()?.toLowerCase() ?? ''
  return MONACO_LANGUAGES[extension] ?? 'plaintext'
}
