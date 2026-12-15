'use client'

import { useMemo } from 'react'
import { Navigate, useParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame } from '@/components/layout/PageLayout'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { ProjectSkillsHub } from '@/components/workbench/project-skills/ProjectSkillsHub'
import { APP_ROUTES } from '@/lib/app-routes'

/** Project-level Skill Hub: the project's private skill catalogue. */
export default function ProjectSkillsPage() {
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
      rail={<PdoContextSidebar page="skills" scope={scope} />}
    >
      <PageFrame className="h-full min-h-0 overflow-hidden" pageId="project-skills">
        <ProjectSkillsHub
          key={JSON.stringify([account.user.id, scope.organizationPublicId, scope.projectPublicId])}
          organizationPublicId={scope.organizationPublicId}
          projectPublicId={scope.projectPublicId}
        />
      </PageFrame>
    </AppShell>
  )
}
