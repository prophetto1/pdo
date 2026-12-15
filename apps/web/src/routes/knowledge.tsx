'use client'

import { useMemo } from 'react'
import { Navigate, useParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame } from '@/components/layout/PageLayout'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { ProjectKnowledgeView } from '@/components/workbench/project-knowledge/ProjectKnowledgeView'
import { APP_ROUTES } from '@/lib/app-routes'

/** Project-level Knowledge: knowledge bases, folders and notes for this project. */
export default function ProjectKnowledgePage() {
  const { organizationPublicId, projectPublicId } = useParams()
  const { account, isAuthenticated } = useAuth()
  const scope = useMemo(
    () => ({
      organizationPublicId: organizationPublicId?.trim() ?? '',
      projectPublicId: projectPublicId?.trim() ?? '',
    }),
    [organizationPublicId, projectPublicId],
  )
  if (!scope.organizationPublicId || !scope.projectPublicId) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }
  if (!isAuthenticated || !account?.user.id) return null
  return (
    <AppShell
      stageVariant="workbench-columns"
      rail={<PdoContextSidebar page="knowledge" scope={scope} />}
    >
      <PageFrame className="h-full min-h-0 overflow-hidden" pageId="project-knowledge">
        <ProjectKnowledgeView
          key={JSON.stringify([account.user.id, scope.organizationPublicId, scope.projectPublicId])}
          organizationPublicId={scope.organizationPublicId}
          projectPublicId={scope.projectPublicId}
        />
      </PageFrame>
    </AppShell>
  )
}
