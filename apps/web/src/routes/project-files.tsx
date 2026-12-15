'use client'

import { useCallback, useMemo } from 'react'
import { Navigate, useLocation, useNavigate, useParams, useSearchParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame } from '@/components/layout/PageLayout'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { ProjectLibraryContent } from '@/components/library/ProjectLibraryContent'
import { APP_ROUTES } from '@/lib/app-routes'
import { readLibraryRouteState, writeLibraryRouteState, type LibraryRouteState } from '@/lib/library-route-state'

/** Project Files is the project's cloud asset library, not the working tree. */
export default function ProjectFilesPage() {
  const { organizationPublicId, projectPublicId } = useParams()
  const { account, isAuthenticated } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const [search] = useSearchParams()
  const scope = useMemo(() => ({
    organizationPublicId: organizationPublicId?.trim() ?? '',
    projectPublicId: projectPublicId?.trim() ?? '',
  }), [organizationPublicId, projectPublicId])
  const state = useMemo(() => ({
    ...readLibraryRouteState(location.pathname, search),
    surface: 'project-files' as const,
  }), [location.pathname, search])
  const onStateChange = useCallback((next: LibraryRouteState) => {
    const query = writeLibraryRouteState(search, next)
    query.delete('surface')
    void navigate({
      pathname: location.pathname,
      search: query.size ? `?${query.toString()}` : '',
      hash: location.hash,
    }, { replace: true })
  }, [location.pathname, location.hash, navigate, search])
  if (!scope.organizationPublicId || !scope.projectPublicId) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }
  if (!isAuthenticated || !account?.user.id) return null
  return (
    <AppShell
      stageVariant="workbench-columns"
      rail={<PdoContextSidebar page="projectFiles" scope={scope} />}
    >
      <PageFrame className="h-full min-h-0 overflow-y-auto" pageId="project-files">
        <ProjectLibraryContent
          key={JSON.stringify([account.user.id, scope.organizationPublicId, scope.projectPublicId])}
          onStateChange={onStateChange}
          scope={scope}
          state={state}
        />
      </PageFrame>
    </AppShell>
  )
}
