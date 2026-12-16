import { ArrowLeft } from 'lucide-react'
import { useLocation } from 'react-router'

import { WorkspaceAiSettingsFrame } from '@/components/admin-ai/WorkspaceAiSettingsFrame'
import { useAuth } from '@/components/auth/AuthProvider'
import { Button } from '@/components/ui/button'
import { useAiSettingsProject } from '@/hooks/use-ai-settings-project'
import { usePlatformOperatorAccess } from '@/hooks/use-platform-operator-access'
import { aiSettingsOrigin, threadAiSettingsHref, type AdminAiSection } from '@/lib/admin-ai-routes'
import { platformOperatorAccessForPrincipal } from '@/lib/platform-operator-access'
import { canonicalOrganizationPublicId } from '@/lib/route-segments'
import { AdminAiContext } from '@/routes/admin-ai-context'
import {
  AdminAiCatalogPage,
  AdminAiHarnessesPage,
  AdminAiOverviewPage,
  AdminAiServiceRolesPage,
  AdminAiVoiceLibraryPage,
} from '@/routes/admin-ai-pages'

const sections = {
  overview: AdminAiOverviewPage,
  'ai-catalog': AdminAiCatalogPage,
  harnesses: AdminAiHarnessesPage,
  'service-roles': AdminAiServiceRolesPage,
  'voice-library': AdminAiVoiceLibraryPage,
}

/** Keep setup in the thread shell so a visit to settings cannot discard unsaved work. */
export function ComputerSetupPanel({
  organizationPublicId,
  projectPublicId,
  section,
  onReturn,
}: {
  organizationPublicId: string
  projectPublicId: string
  section: AdminAiSection
  onReturn: () => void
}) {
  const { account, isAccountLoading, isSessionChecking, isAuthenticated } = useAuth()
  const hostedCatalog = section.id === 'harnesses'
  const access = usePlatformOperatorAccess(!hostedCatalog)
  const { pathname, search } = useLocation()
  const { project, retryProject } = useAiSettingsProject(organizationPublicId, projectPublicId)
  const verified = platformOperatorAccessForPrincipal(access.data, account?.user.email)
  const sameOrganization = canonicalOrganizationPublicId(account?.organization?.public_id ?? '') === canonicalOrganizationPublicId(organizationPublicId)
  const checking = isAccountLoading || isSessionChecking || (!hostedCatalog && (access.isPending || access.isFetching))
  const allowed = isAuthenticated && sameOrganization &&
    (hostedCatalog || (verified?.allowed && verified.scope === 'local-runtime'))
  const state = checking ? 'checking' : !hostedCatalog && access.isError ? 'error' : allowed ? 'allowed' : 'denied'
  const hrefFor = (href: string) => threadAiSettingsHref(pathname, search, href)
  const organizationName = account?.organization?.name || 'Workspace'
  const Page = sections[section.id]

  return (
    <WorkspaceAiSettingsFrame
      context={project.state === 'ready' ? project.name : organizationName}
      section={section.href}
      hrefFor={state === 'allowed' ? hrefFor : undefined}
      returnAction={
        <Button type="button" variant="ghost" size="sm" onClick={onReturn}>
          <ArrowLeft aria-hidden="true" />
          Back to thread
        </Button>
      }
    >
      <div className="flex h-full min-h-0 flex-col overflow-auto" data-testid="computer-setup" data-setup-access={state}>
        {state === 'checking' && <p role="status" className="p-6 text-sm text-muted-foreground">Checking settings access?</p>}
        {state === 'error' && (
          <div className="p-6">
            <p>Settings access could not be verified.</p>
            <button type="button" className="mt-2 underline" onClick={() => void access.refetch()}>Retry access check</button>
          </div>
        )}
        {state === 'denied' && <p className="p-6 text-sm text-muted-foreground">You don’t have access to this settings page.</p>}
        {state === 'allowed' && (
          <AdminAiContext.Provider value={{
            organizationName,
            organizationPublicId,
            project,
            retryProject: () => { void retryProject() },
            origin: aiSettingsOrigin(pathname),
            hrefFor,
          }}>
            <Page />
          </AdminAiContext.Provider>
        )}
      </div>
    </WorkspaceAiSettingsFrame>
  )
}
