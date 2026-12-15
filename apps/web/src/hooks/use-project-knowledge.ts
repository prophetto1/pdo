/** Project Knowledge hooks: knowledge bases, their entries, and entry edits. */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  createProjectKnowledgeBase,
  createProjectKnowledgeEntry,
  deleteProjectKnowledgeEntry,
  listProjectKnowledgeBases,
  listProjectKnowledgeEntries,
  updateProjectKnowledgeEntry,
  type CreateKnowledgeEntryInput,
  type ProjectKnowledgeEntry,
  type UpdateKnowledgeEntryInput,
} from '@/lib/project-knowledge-api'

export function projectKnowledgeQueryKey(organizationPublicId: string, projectPublicId: string) {
  return ['project-knowledge', organizationPublicId, projectPublicId] as const
}

export function useProjectKnowledgeBases(organizationPublicId: string, projectPublicId: string) {
  return useQuery({
    queryKey: [...projectKnowledgeQueryKey(organizationPublicId, projectPublicId), 'bases'],
    queryFn: () => listProjectKnowledgeBases(organizationPublicId, projectPublicId),
    select: (data) => data.items,
    staleTime: 30_000,
  })
}

export function useProjectKnowledgeEntries(
  organizationPublicId: string,
  projectPublicId: string,
  knowledgeBaseId: string | null,
  search = '',
) {
  return useInfiniteQuery({
    queryKey: [
      ...projectKnowledgeQueryKey(organizationPublicId, projectPublicId),
      'entries',
      knowledgeBaseId,
      search.trim(),
    ],
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      listProjectKnowledgeEntries(
        organizationPublicId,
        projectPublicId,
        knowledgeBaseId as string,
        { search: search || undefined, limit: 200, offset: pageParam },
      ),
    getNextPageParam: ({ items, offset, limit }) =>
      items.length === limit ? offset + limit : undefined,
    select: ({ pages }) => {
      const entries = new Map<string, ProjectKnowledgeEntry>()
      for (const { items } of pages) {
        for (const item of items) entries.set(item.id, item)
      }
      return Array.from(entries.values())
    },
    enabled: Boolean(knowledgeBaseId),
  })
}

export function useCreateKnowledgeBase(organizationPublicId: string, projectPublicId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (input: { name: string; description?: string }) =>
      createProjectKnowledgeBase(organizationPublicId, projectPublicId, input),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: projectKnowledgeQueryKey(organizationPublicId, projectPublicId),
      }),
  })
}

export function useCreateKnowledgeEntry(
  organizationPublicId: string,
  projectPublicId: string,
  knowledgeBaseId: string,
) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (input: CreateKnowledgeEntryInput) =>
      createProjectKnowledgeEntry(organizationPublicId, projectPublicId, knowledgeBaseId, input),
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: projectKnowledgeQueryKey(organizationPublicId, projectPublicId),
      })
    },
  })
}

export function useUpdateKnowledgeEntry(
  organizationPublicId: string,
  projectPublicId: string,
  knowledgeBaseId: string,
  entryId: string,
) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (input: UpdateKnowledgeEntryInput) =>
      updateProjectKnowledgeEntry(
        organizationPublicId,
        projectPublicId,
        knowledgeBaseId,
        entryId,
        input,
      ),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: projectKnowledgeQueryKey(organizationPublicId, projectPublicId),
      }),
  })
}

export function useDeleteKnowledgeEntry(
  organizationPublicId: string,
  projectPublicId: string,
  knowledgeBaseId: string,
) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (entryId: string) =>
      deleteProjectKnowledgeEntry(organizationPublicId, projectPublicId, knowledgeBaseId, entryId),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: projectKnowledgeQueryKey(organizationPublicId, projectPublicId),
      }),
  })
}
