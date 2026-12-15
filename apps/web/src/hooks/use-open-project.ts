import { useRef } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate } from 'react-router'

import { usePlatformOperatorAccess } from '@/hooks/use-platform-operator-access'
import { projectLibraryRoute } from '@/lib/app-routes'
import { isLocalPdoRuntime } from '@/lib/pdo-api'
import { openProjectRoom, type Project } from '@/lib/projects-client'
import { QUERY_KEYS } from '@/lib/query-policy'

export function projectNeedsFolderSelection(project: Project) {
  return projectOpenAction(project) !== 'Open'
}

export function projectOpenAction(project: Project) {
  const status = project.pdo?.status
  if (status !== 'unattached' && status !== 'unavailable' && status !== 'invalid') return 'Open'

  const hosted = typeof window !== 'undefined' && !isLocalPdoRuntime(window.location.href)
  if (hosted) return 'Working folder'
  if (status === 'unattached') return 'Select folder'
  return status === 'unavailable' ? 'Locate folder' : 'Review folder'
}

/** Both entries use the registry's room resolver and leave folder recovery in Projects. */
export function useOpenProject(organizationId: string | null, needsFolder: (project: Project) => void) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const access = usePlatformOperatorAccess()
  const location = useLocation()
  const currentRoute = useRef(location.key)
  currentRoute.current = location.key
  const inFlight = useRef(false)
  const mutation = useMutation({
    mutationFn: (project: Project) => openProjectRoom(organizationId!, project, {
      canInitialize: Boolean(access.data) && !access.isFetching,
    }),
    onSettled: () => { inFlight.current = false },
  })
  function openProject(project: Project) {
    if (!organizationId || inFlight.current) return
    if (projectNeedsFolderSelection(project)) { needsFolder(project); return }
    inFlight.current = true
    mutation.mutate(project, {
      onSuccess: (opened) => {
        if (currentRoute.current !== location.key) return
        void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.organization.projects(organizationId) })
        void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.agentDefinitions.list(organizationId, opened.project_id) })
        navigate(projectLibraryRoute({
          organizationPublicId: organizationId,
          projectPublicId: opened.project_id,
        }))
      },
    })
  }
  return { openProject, isOpeningProject: mutation.isPending,
    openingProjectId: mutation.isPending ? mutation.variables.project_id : null }
}
