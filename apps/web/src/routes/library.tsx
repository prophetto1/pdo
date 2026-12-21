'use client'

import { useCallback, useMemo } from 'react'
import { Navigate, useLocation, useNavigate, useParams, useSearchParams } from 'react-router'
import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame } from '@/components/layout/PageLayout'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { FileExplorerBoundary } from '@/components/library/CloudFileExplorer'
import { ProjectFilesWorkspaceView } from '@/components/library/ProjectFilesWorkspaceView'
import '@/components/workbench/project-threads.css'
import { APP_ROUTES, projectLibraryRoute, projectProjectFilesRoute } from '@/lib/app-routes'
import { readLibraryRouteState, writeLibraryRouteState, type LibraryRouteState } from '@/lib/library-route-state'

/** Route/auth identity and navigation have one owner; the inner page owns content. */
export default function LibraryPage() {
  const { organizationPublicId, projectPublicId } = useParams()
  const { account, isAuthenticated } = useAuth()
  const location = useLocation()
  const navigate = useNavigate()
  const [search] = useSearchParams()
  const scope = useMemo(() => ({
    organizationPublicId: organizationPublicId?.trim() ?? '',
    projectPublicId: projectPublicId?.trim() ?? '',
  }), [organizationPublicId, projectPublicId])
  const state = useMemo(() => readLibraryRouteState(location.pathname, search), [location.pathname, search])
  const onStateChange = useCallback((next: LibraryRouteState) => {
    const query = writeLibraryRouteState(search, next).toString()
    const pathname = !next.uploadRequested && location.pathname.endsWith('/library/new')
      ? projectLibraryRoute(scope) : location.pathname
    void navigate({ pathname, search: query ? `?${query}` : '', hash: location.hash }, { replace: true })
  }, [location.pathname, location.hash, navigate, scope, search])
  if (!scope.organizationPublicId || !scope.projectPublicId) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }
  if (!isAuthenticated || !account?.user.id) return null
  const surface = state.surface === 'changes' ? 'changes' : 'explorer'
  if (state.surface === 'project-files' || state.uploadRequested || location.pathname.endsWith('/library/new')) {
    const base = projectProjectFilesRoute({
      ...scope,
      action: state.uploadRequested ? 'upload' : null,
      category: state.category,
      view: state.view,
    })
    const carried = new URLSearchParams(search)
    for (const key of ['surface', 'category', 'view', 'action']) carried.delete(key)
    const extra = carried.toString()
    return <Navigate replace to={extra ? `${base}${base.includes('?') ? '&' : '?'}${extra}` : base} />
  }
  return (
    <AppShell
      stageVariant="workbench-columns"
      rail={<PdoContextSidebar page="library" scope={scope} />}
    >
      <PageFrame className="h-full min-h-0 auto-rows-[minmax(0,1fr)] overflow-hidden" pageId="library">
        <FileExplorerBoundary
          key={JSON.stringify([account.user.id, scope.organizationPublicId, scope.projectPublicId])}
          userId={account.user.id}
          scope={scope}
          changes={surface === 'changes'}
          onExitChanges={() => onStateChange({ ...state, surface: 'explorer' })}
        >
          <ProjectFilesWorkspaceView
            onSurfaceChange={(next) => onStateChange({ ...state, surface: next })}
            scope={scope}
            surface={surface}
          />
        </FileExplorerBoundary>
      </PageFrame>
    </AppShell>
  )
}
