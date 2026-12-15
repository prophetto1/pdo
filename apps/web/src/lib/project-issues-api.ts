/**
 * Project Issues API client.
 *
 * Mirrors the project-scoped issues backend: boards, issues, and per-issue
 * comments. The shape follows the donor issue surface
 * (`workspace/frontend/components/issues`, Apache-2.0, commit
 * 4d8890c382ae0951ee29090ace8d292232099a3c) minus the parts PDO does not have:
 * attachments, mentions, agent progress, participants and signal counts.
 */
import { pdoJson } from '@/lib/pdo-api'

export type IssueStatus = 'open' | 'in_progress' | 'paused' | 'closed'

export type ProjectIssue = {
  id: string
  organization_id: string
  project_id: string
  board_id: string | null
  number: number
  title: string
  description: string
  status: IssueStatus
  assignee_user_id: string | null
  due_date: string | null
  labels: string[]
  created_by_user_id: string
  created_at: string
  updated_at: string
}

export type ProjectIssueBoard = {
  id: string
  name: string
  is_default: boolean
  issue_count: number
  created_at: string
  updated_at: string
}

export type ProjectIssueComment = {
  id: string
  issue_id: string
  author_user_id: string
  content: string
  created_at: string
}

export type ProjectIssueDetail = {
  issue: ProjectIssue
  comments: ProjectIssueComment[]
}

export type ProjectIssueListResponse = {
  items: ProjectIssue[]
  limit: number
  offset: number
}

export type CreateProjectIssueInput = {
  title: string
  description?: string
  status?: IssueStatus
  assignee_user_id?: string | null
  due_date?: string | null
  board_id?: string | null
  labels?: string[]
}

export type UpdateProjectIssueInput = Partial<CreateProjectIssueInput>

function projectIssuesPath(organizationPublicId: string, projectPublicId: string) {
  return `/api/o/${encodeURIComponent(organizationPublicId)}/projects/${encodeURIComponent(
    projectPublicId,
  )}/issues`
}

function jsonInit(method: 'POST' | 'PATCH', body: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

export async function listProjectIssues(
  organizationPublicId: string,
  projectPublicId: string,
  options: {
    status?: IssueStatus
    assignee_user_id?: string
    board_id?: string
    search?: string
    limit?: number
    offset?: number
  } = {},
) {
  const params = new URLSearchParams()
  if (options.status) params.set('status', options.status)
  if (options.assignee_user_id) params.set('assignee_user_id', options.assignee_user_id)
  if (options.board_id) params.set('board_id', options.board_id)
  if (options.search?.trim()) params.set('search', options.search.trim())
  if (options.limit !== undefined) params.set('limit', String(options.limit))
  if (options.offset !== undefined) params.set('offset', String(options.offset))
  const query = params.toString()
  return pdoJson<ProjectIssueListResponse>(
    `${projectIssuesPath(organizationPublicId, projectPublicId)}${query ? `?${query}` : ''}`,
  )
}

export async function getProjectIssue(
  organizationPublicId: string,
  projectPublicId: string,
  issueId: string,
) {
  return pdoJson<ProjectIssueDetail>(
    `${projectIssuesPath(organizationPublicId, projectPublicId)}/${encodeURIComponent(issueId)}`,
  )
}

export async function createProjectIssue(
  organizationPublicId: string,
  projectPublicId: string,
  input: CreateProjectIssueInput,
) {
  return pdoJson<ProjectIssue>(
    projectIssuesPath(organizationPublicId, projectPublicId),
    jsonInit('POST', input),
  )
}

export async function updateProjectIssue(
  organizationPublicId: string,
  projectPublicId: string,
  issueId: string,
  input: UpdateProjectIssueInput,
) {
  return pdoJson<ProjectIssue>(
    `${projectIssuesPath(organizationPublicId, projectPublicId)}/${encodeURIComponent(issueId)}`,
    jsonInit('PATCH', input),
  )
}

export async function listIssueBoards(organizationPublicId: string, projectPublicId: string) {
  return pdoJson<{ items: ProjectIssueBoard[] }>(
    `${projectIssuesPath(organizationPublicId, projectPublicId)}/boards`,
  )
}

export async function createIssueBoard(
  organizationPublicId: string,
  projectPublicId: string,
  name: string,
) {
  return pdoJson<ProjectIssueBoard>(
    `${projectIssuesPath(organizationPublicId, projectPublicId)}/boards`,
    jsonInit('POST', { name }),
  )
}

export async function renameIssueBoard(
  organizationPublicId: string,
  projectPublicId: string,
  boardId: string,
  name: string,
) {
  return pdoJson<ProjectIssueBoard>(
    `${projectIssuesPath(organizationPublicId, projectPublicId)}/boards/${encodeURIComponent(boardId)}`,
    jsonInit('PATCH', { name }),
  )
}

export async function deleteIssueBoard(
  organizationPublicId: string,
  projectPublicId: string,
  boardId: string,
) {
  return pdoJson<{ deleted: boolean }>(
    `${projectIssuesPath(organizationPublicId, projectPublicId)}/boards/${encodeURIComponent(boardId)}`,
    { method: 'DELETE' },
  )
}

export async function createIssueComment(
  organizationPublicId: string,
  projectPublicId: string,
  issueId: string,
  content: string,
) {
  return pdoJson<ProjectIssueComment>(
    `${projectIssuesPath(organizationPublicId, projectPublicId)}/${encodeURIComponent(issueId)}/comments`,
    jsonInit('POST', { content }),
  )
}
