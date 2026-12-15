/**
 * Canonical React Query key for project notes (Tasker /api/note).
 * Shared by ProjectNotesWorkspace (standalone project `/notes`) and apps/web
 * useProjectNotes (Home, dock, widgets) so list/create/update/archive share one cache.
 */
export function projectNotesQueryKey(
  organizationPublicId: string | null | undefined,
  projectPublicId: string | null | undefined,
) {
  return [
    'lia-tasker-notes',
    organizationPublicId ?? null,
    projectPublicId ?? null,
  ] as const
}

export type ProjectNotesQueryKey = ReturnType<typeof projectNotesQueryKey>
