import { ArrowLeft } from 'lucide-react'
import { Link, Navigate, useLocation, useParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { HarnessSettings } from '@/components/organization-settings/HarnessSettings'
import { Button } from '@/components/ui/button'
import { useAiSettingsProject } from '@/hooks/use-ai-settings-project'
import { APP_ROUTES } from '@/lib/app-routes'
import { aiSettingsReturn, readAiSettingsOrigin } from '@/lib/harness-setup'
import { canonicalOrganizationPublicId } from '@/lib/route-segments'

export function OrganizationAiPage() {
  const { account, isAccountLoading, isSessionChecking, isAuthenticated } = useAuth()
  const { organizationPublicId = '' } = useParams()
  const { search } = useLocation()
  const activeId = account?.organization?.public_id?.trim()
  const sameOrganization = activeId && canonicalOrganizationPublicId(activeId) === canonicalOrganizationPublicId(organizationPublicId)
  const requested = readAiSettingsOrigin(search)
  const origin = sameOrganization && requested?.organizationPublicId === canonicalOrganizationPublicId(activeId)
    ? requested : null
  const { project, retryProject } = useAiSettingsProject(
    origin?.organizationPublicId, origin?.projectPublicId,
    new URLSearchParams(search).has('from') && !origin,
  )

  if (isAccountLoading || isSessionChecking) return <p role="status">Loading organization…</p>
  if (!isAuthenticated || !activeId || !sameOrganization) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }

  const destination = aiSettingsReturn(origin?.kind === 'projects' || project.state === 'ready' ? origin : null)
  const rail = project.state === 'ready' ? (
    <PdoContextSidebar
      scope={{ organizationPublicId: activeId, projectPublicId: project.publicId }}
      page="settings"
      threadHref={origin?.kind === 'chat' ? origin.href : undefined}
    />
  ) : undefined

  return (
    <AppShell stageVariant="workbench-columns" rail={rail}>
      <section aria-label="AI" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background">
        {origin?.projectPublicId && project.state === 'pending'
          ? <span role="status" className="px-4 py-2 text-sm text-muted-foreground">Checking project</span>
          : <div className="flex shrink-0 items-center gap-3 border-b px-3 py-2">
              <Button asChild variant="ghost" size="sm">
                <Link to={destination.href} state={{ returnFromAiSettings: true }}>
                  <ArrowLeft aria-hidden="true" />{destination.label}
                </Link>
              </Button>
              <span className="truncate text-sm text-muted-foreground">
                {project.state === 'ready' ? project.name : account?.organization?.name}
              </span>
            </div>}
        <HarnessSettings organizationPublicId={activeId} project={project} retryProject={() => void retryProject()} />
      </section>
    </AppShell>
  )
}
