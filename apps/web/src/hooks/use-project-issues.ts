/**
 * Project Issues hooks.
 *
 * One query-key root per project so every mutation invalidates the list, the
 * detail and the board counts together.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  createIssueComment,
  createProjectIssue,
  getProjectIssue,
  listIssueBoards,
  listProjectIssues,
  updateProjectIssue,
  type CreateProjectIssueInput,
  type IssueStatus,
  type UpdateProjectIssueInput,
} from '@/lib/project-issues-api'

export function projectIssuesQueryKey(organizationPublicId: string, projectPublicId: string) {
  return ['project-issues', organizationPublicId, projectPublicId] as const
}

export function useProjectIssues(
  organizationPublicId: string,
  projectPublicId: string,
  filters: { status?: IssueStatus; search?: string; boardId?: string; assigneeUserId?: string } = {},
) {
  const status = filters.status
  const search = filters.search?.trim() ?? ''
  const boardId = filters.boardId && filters.boardId !== 'all' ? filters.boardId : undefined
  return useQuery({
    queryKey: [
      ...projectIssuesQueryKey(organizationPublicId, projectPublicId),
      'list',
      { status: status ?? null, search, boardId: boardId ?? null, assignee: filters.assigneeUserId ?? null },
    ],
    queryFn: () =>
      listProjectIssues(organizationPublicId, projectPublicId, {
        status,
        search: search || undefined,
        board_id: boardId,
        assignee_user_id: filters.assigneeUserId,
        limit: 200,
      }),
    select: (data) => data.items,
  })
}

export function useProjectIssueDetail(
  organizationPublicId: string,
  projectPublicId: string,
  issueId: string | null,
) {
  return useQuery({
    queryKey: [
      ...projectIssuesQueryKey(organizationPublicId, projectPublicId),
      'detail',
      issueId,
    ],
    queryFn: () => getProjectIssue(organizationPublicId, projectPublicId, issueId as string),
    enabled: Boolean(issueId),
  })
}

export function useIssueBoards(organizationPublicId: string, projectPublicId: string) {
  return useQuery({
    queryKey: [...projectIssuesQueryKey(organizationPublicId, projectPublicId), 'boards'],
    queryFn: () => listIssueBoards(organizationPublicId, projectPublicId),
    select: (data) => data.items,
    staleTime: 30_000,
  })
}

export function useCreateProjectIssue(organizationPublicId: string, projectPublicId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (input: CreateProjectIssueInput) =>
      createProjectIssue(organizationPublicId, projectPublicId, input),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: projectIssuesQueryKey(organizationPublicId, projectPublicId),
      }),
  })
}

export function useUpdateProjectIssue(
  organizationPublicId: string,
  projectPublicId: string,
  issueId: string,
) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (input: UpdateProjectIssueInput) =>
      updateProjectIssue(organizationPublicId, projectPublicId, issueId, input),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: projectIssuesQueryKey(organizationPublicId, projectPublicId),
      }),
  })
}

export function useCreateIssueComment(
  organizationPublicId: string,
  projectPublicId: string,
  issueId: string,
) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (content: string) =>
      createIssueComment(organizationPublicId, projectPublicId, issueId, content),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: projectIssuesQueryKey(organizationPublicId, projectPublicId),
      }),
  })
}
