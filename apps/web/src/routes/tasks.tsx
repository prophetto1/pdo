import { lazy, Suspense } from 'react'
import { Link, Navigate, useParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame } from '@/components/layout/PageLayout'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { APP_ROUTES, projectIssuesRoute } from '@/lib/app-routes'
import { pdoTaskerOrigin } from '@/lib/tasker-client'

const ProjectTasks = lazy(() => import('@/components/workbench/project-tasks/ProjectTasks'))

export default function ProjectTasksPage() {
  const { organizationPublicId, projectPublicId } = useParams()
  const { account, isAuthenticated } = useAuth()
  if (!organizationPublicId || !projectPublicId) return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  if (!isAuthenticated || !account) return null
  const scope = { organizationPublicId, projectPublicId }
  return (
    <AppShell stageVariant="workbench-columns" rail={<PdoContextSidebar page="tasks" scope={scope} />}>
      <PageFrame className="h-full min-h-0 overflow-hidden" pageId="project-tasks">
        {pdoTaskerOrigin
          ? <Suspense fallback={<div role="status" className="p-6 text-sm">Loading tasks…</div>}>
              <ProjectTasks key={JSON.stringify([account.user.id, organizationPublicId, projectPublicId])}
                origin={pdoTaskerOrigin} account={account} scope={scope} />
            </Suspense>
          : <div className="p-6 text-sm">Tasks are unavailable here. <Link className="underline" to={projectIssuesRoute(scope)}>Open Issues</Link></div>}
      </PageFrame>
    </AppShell>
  )
}
