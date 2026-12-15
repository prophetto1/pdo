import type { ReactNode } from 'react'
import { Link, useLocation } from 'react-router'
import { ArrowLeft } from 'lucide-react'

import { WorkspaceAiSettingsFrame } from '@/components/admin-ai/WorkspaceAiSettingsFrame'
import { AppShell } from '@/components/layout/AppShell'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { Button } from '@/components/ui/button'
import { aiSettingsHref, aiSettingsReturn } from '@/lib/admin-ai-routes'
import { useAdminAiScope } from '@/routes/admin-ai-context'

export function AdminHostShell({ children }: { children: ReactNode }) {
  const { pathname } = useLocation()
  const { origin, project, organizationName, organizationPublicId } = useAdminAiScope()
  const returnOrigin = origin?.kind === 'projects' || project.state === 'ready' ? origin : null
  const destination = aiSettingsReturn(returnOrigin)
  const returnAction = origin?.projectPublicId && project.state === 'pending'
    ? <span role="status" className="text-sm text-muted-foreground">Checking project</span>
    : (
      <Button asChild variant="ghost" size="sm">
        <Link to={destination.href} state={{ returnFromAiSettings: true }}>
          <ArrowLeft aria-hidden="true" />
          {destination.label}
        </Link>
      </Button>
    )
  const rail = project.state === 'ready' ? (
    <PdoContextSidebar
      scope={{ organizationPublicId, projectPublicId: project.publicId }}
      page="settings"
      threadHref={origin?.kind === 'chat' ? origin.href : undefined}
    />
  ) : undefined

  return (
    <AppShell stageVariant="workbench-columns" rail={rail}>
      <WorkspaceAiSettingsFrame
        context={project.state === 'ready' ? project.name : organizationName}
        section={pathname}
        hrefFor={(href) => aiSettingsHref(href, origin)}
        returnAction={returnAction}
      >
        {children}
      </WorkspaceAiSettingsFrame>
    </AppShell>
  )
}
