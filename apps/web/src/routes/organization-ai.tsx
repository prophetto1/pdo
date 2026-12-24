import { ArrowLeft } from 'lucide-react'
import { Link, Navigate, useLocation, useParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageHeader } from '@/components/layout/PageLayout'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { HarnessSettings } from '@/components/organization-settings/HarnessSettings'
import { OrganizationHarnessMarketplace } from '@/components/organization-settings/OrganizationHarnessMarketplace'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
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
  const projectName = project.state === 'ready' ? project.name : undefined
  const rail = project.state === 'ready' ? (
    <PdoContextSidebar
      scope={{ organizationPublicId: activeId, projectPublicId: project.publicId }}
      page="settings"
      threadHref={origin?.kind === 'chat' ? origin.href : undefined}
    />
  ) : undefined

  return (
    <AppShell rail={rail}>
      <ScrollArea className="min-h-0 min-w-0 flex-1">
        <PageFrame pageId="harnesses">
          <PageHeader
            title={project.state === 'unselected' ? 'AI' : 'Providers & harnesses'}
            description={projectName ?? account?.organization?.name}
            actions={<Button asChild variant="outline" size="sm">
              <Link to={destination.href} state={{ returnFromAiSettings: true }}>
                <ArrowLeft aria-hidden="true" />{destination.label}
              </Link>
            </Button>}
          />
          {origin?.projectPublicId && project.state === 'pending'
            ? <p role="status" className="text-sm text-muted-foreground">Checking project…</p>
            : null}
          {project.state === 'unselected'
            ? <OrganizationHarnessMarketplace organizationPublicId={activeId} />
            : <HarnessSettings organizationPublicId={activeId} project={project} pendingProjectId={origin?.projectPublicId}
              retryProject={() => void retryProject()} embedded />}
        </PageFrame>
      </ScrollArea>
    </AppShell>
  )
}
