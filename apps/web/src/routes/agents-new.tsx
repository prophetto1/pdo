import { Navigate, useNavigate, useParams } from 'react-router'

import { HostedAgentForm } from '@/components/agents/HostedAgents'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame } from '@/components/layout/PageLayout'
import { ScrollArea } from '@/components/ui/scroll-area'
import { APP_ROUTES, projectAgentsRoute } from '@/lib/app-routes'
export default function AgentCreatePage() {
  const navigate = useNavigate()
  const { organizationPublicId, projectPublicId } = useParams<{
    organizationPublicId?: string
    projectPublicId?: string
  }>()
  const organizationId = organizationPublicId?.trim()
  const projectId = projectPublicId?.trim()

  if (!organizationId || !projectId) {
    return <Navigate to={APP_ROUTES.organizationUnavailable} replace />
  }

  const backToRoster = () => {
    navigate(projectAgentsRoute({
      organizationPublicId: organizationId,
      projectPublicId: projectId,
    }))
  }

  return (
    <AppShell stageVariant="workbench-columns">
      <ScrollArea className="min-h-0 flex-1">
        <PageFrame pageId="agents-new">
          <HostedAgentForm scope={{ organizationPublicId: organizationId, projectPublicId: projectId }}
            onCancel={backToRoster} />
        </PageFrame>
      </ScrollArea>
    </AppShell>
  )
}
