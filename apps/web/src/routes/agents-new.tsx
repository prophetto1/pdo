import { Navigate, useNavigate, useParams } from 'react-router'

import { HostedAgentForm } from '@/components/agents/HostedAgents'
import { hostedAgentPages } from '@/lib/agent-builds-api'
import { AgentBuilderForm } from '@/components/agents/AgentBuilderForm'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame } from '@/components/layout/PageLayout'
import { ScrollArea } from '@/components/ui/scroll-area'
import { APP_ROUTES, projectAgentDetailRoute, projectAgentsRoute } from '@/lib/app-routes'
import { isLocalPdoRuntime } from '@/lib/pdo-api'

/**
 * Create-agent page — a real surface, not a modal layer.
 *
 * "New agent" navigates here from the roster; the builder renders inline in
 * the same page system (AgentBuilderForm variant="page"). Cancel returns to
 * the roster; a created agent navigates to its detail page.
 */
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
          {hostedAgentPages() ? (
            <HostedAgentForm scope={{ organizationPublicId: organizationId, projectPublicId: projectId }}
              onCancel={backToRoster} />
          ) : <AgentBuilderForm
            enablePresetSetup={typeof window !== 'undefined' && isLocalPdoRuntime(window.location.href)}
            formIdPrefix="agent-create-page"
            onCancel={backToRoster}
            onCreated={(agent) => {
              navigate(projectAgentDetailRoute({
                organizationPublicId: organizationId,
                projectPublicId: projectId,
                agentPublicId: agent.public_id,
              }))
            }}
            organizationPublicId={organizationId}
            projectPublicId={projectId}
            variant="page"
          />}
        </PageFrame>
      </ScrollArea>
    </AppShell>
  )
}
