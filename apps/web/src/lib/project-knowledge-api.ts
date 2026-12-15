/**
 * Project Knowledge API client.
 *
 * Mirrors the project-scoped knowledge endpoints (folders and entries inside a
 * knowledge base). The surface follows the donor knowledge view
 * (`workspace/frontend/components/knowledge`, Apache-2.0, commit
 * 4d8890c382ae0951ee29090ace8d292232099a3c) minus export and document uploads,
 * which PDO does not have for project knowledge yet.
 */
import { pdoJson } from '@/lib/pdo-api'

export type ProjectKnowledgeBase = {
  id: string
  organization_id: string
  project_id: string | null
  name: string
  description: string
  status: string
  document_count: number
  created_at: string
  updated_at: string
}

export type KnowledgeEntryKind = 'folder' | 'entry'

export type ProjectKnowledgeEntry = {
  id: string
  organization_id: string
  project_id: string | null
  knowledge_base_id: string
  parent_path: string
  kind: KnowledgeEntryKind
  title: string
  slug: string
  content: string
  status: string
  visibility: 'private' | 'organization'
  created_at: string
  updated_at: string
}

export type CreateKnowledgeEntryInput = {
  kind?: KnowledgeEntryKind
  title: string
  content?: string
  slug?: string | null
  parent_path?: string
  visibility?: 'private' | 'organization'
}

export type UpdateKnowledgeEntryInput = {
  title?: string
  content?: string
  slug?: string
  parent_path?: string
  status?: 'active' | 'archived'
  visibility?: 'private' | 'organization'
}

function projectKnowledgePath(organizationPublicId: string, projectPublicId: string) {
  return `/api/o/${encodeURIComponent(organizationPublicId)}/projects/${encodeURIComponent(
    projectPublicId,
  )}/knowledge-bases`
}

function jsonInit(method: 'POST' | 'PATCH', body: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

export async function listProjectKnowledgeBases(
  organizationPublicId: string,
  projectPublicId: string,
) {
  return pdoJson<{ items: ProjectKnowledgeBase[] }>(
    projectKnowledgePath(organizationPublicId, projectPublicId),
  )
}

export async function createProjectKnowledgeBase(
  organizationPublicId: string,
  projectPublicId: string,
  input: { name: string; description?: string },
) {
  return pdoJson<ProjectKnowledgeBase>(
    projectKnowledgePath(organizationPublicId, projectPublicId),
    jsonInit('POST', input),
  )
}

export async function listProjectKnowledgeEntries(
  organizationPublicId: string,
  projectPublicId: string,
  knowledgeBaseId: string,
  options: { parent_path?: string; kind?: KnowledgeEntryKind; search?: string; limit?: number; offset?: number } = {},
) {
  const params = new URLSearchParams()
  if (options.parent_path) params.set('parent_path', options.parent_path)
  if (options.kind) params.set('kind', options.kind)
  if (options.search?.trim()) params.set('search', options.search.trim())
  if (options.limit !== undefined) params.set('limit', String(options.limit))
  if (options.offset !== undefined) params.set('offset', String(options.offset))
  const query = params.toString()
  return pdoJson<{ items: ProjectKnowledgeEntry[]; limit: number; offset: number }>(
    `${projectKnowledgePath(organizationPublicId, projectPublicId)}/${encodeURIComponent(
      knowledgeBaseId,
    )}/entries${query ? `?${query}` : ''}`,
  )
}

export async function createProjectKnowledgeEntry(
  organizationPublicId: string,
  projectPublicId: string,
  knowledgeBaseId: string,
  input: CreateKnowledgeEntryInput,
) {
  return pdoJson<ProjectKnowledgeEntry>(
    `${projectKnowledgePath(organizationPublicId, projectPublicId)}/${encodeURIComponent(
      knowledgeBaseId,
    )}/entries`,
    jsonInit('POST', input),
  )
}

export async function updateProjectKnowledgeEntry(
  organizationPublicId: string,
  projectPublicId: string,
  knowledgeBaseId: string,
  entryId: string,
  input: UpdateKnowledgeEntryInput,
) {
  return pdoJson<ProjectKnowledgeEntry>(
    `${projectKnowledgePath(organizationPublicId, projectPublicId)}/${encodeURIComponent(
      knowledgeBaseId,
    )}/entries/${encodeURIComponent(entryId)}`,
    jsonInit('PATCH', input),
  )
}

export async function deleteProjectKnowledgeEntry(
  organizationPublicId: string,
  projectPublicId: string,
  knowledgeBaseId: string,
  entryId: string,
) {
  return pdoJson<{ deleted: boolean }>(
    `${projectKnowledgePath(organizationPublicId, projectPublicId)}/${encodeURIComponent(
      knowledgeBaseId,
    )}/entries/${encodeURIComponent(entryId)}`,
    { method: 'DELETE' },
  )
}
