import { ArrowLeft } from 'lucide-react'

import { useAuth } from '@/components/auth/AuthProvider'
import { HarnessSettings } from '@/components/organization-settings/HarnessSettings'
import { Button } from '@/components/ui/button'
import { useAiSettingsProject } from '@/hooks/use-ai-settings-project'
import { canonicalOrganizationPublicId } from '@/lib/route-segments'

/** Keep the thread mounted so closing organization AI restores the unsent draft. */
export function ComputerSetupPanel({ organizationPublicId, projectPublicId, onReturn }: {
  organizationPublicId: string
  projectPublicId: string
  onReturn: () => void
}) {
  const { account, isAccountLoading, isSessionChecking, isAuthenticated } = useAuth()
  const { project, retryProject } = useAiSettingsProject(organizationPublicId, projectPublicId)
  const activeId = account?.organization?.public_id
  const allowed = isAuthenticated && activeId && canonicalOrganizationPublicId(activeId) === canonicalOrganizationPublicId(organizationPublicId)
  const state = isAccountLoading || isSessionChecking ? 'checking' : allowed ? 'allowed' : 'denied'

  return (
    <section aria-label="AI" data-testid="computer-setup" data-setup-access={state}
      className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background">
      <div className="shrink-0 border-b px-3 py-2">
        <Button type="button" variant="ghost" size="sm" onClick={onReturn}>
          <ArrowLeft aria-hidden="true" />Back to thread
        </Button>
      </div>
      {state === 'checking' && <p role="status" className="p-6">Checking access…</p>}
      {state === 'denied' && <p role="alert" className="p-6">Organization unavailable</p>}
      {state === 'allowed' && (
        <HarnessSettings organizationPublicId={organizationPublicId} project={project}
          startAtOrganization retryProject={() => void retryProject()} />
      )}
    </section>
  )
}
