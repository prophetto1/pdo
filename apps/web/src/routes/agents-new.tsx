import { IconArrowLeft } from '@tabler/icons-react'
import { Navigate, useNavigate, useParams } from 'react-router'

import { AgentBuilderForm } from '@/components/agents/AgentBuilderForm'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageHeader } from '@/components/layout/PageLayout'
import { Button } from '@/components/ui/button'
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
          <PageHeader
            title="New agent"
            description="Creates an isolated agent home in this project's .pdo repository."
            actions={(
              <Button
                className="h-8 gap-1.5 rounded-[5px]"
                onClick={backToRoster}
                size="sm"
                variant="ghost"
              >
                <IconArrowLeft className="size-3.5" />
                Back to agents
              </Button>
            )}
          />

          <AgentBuilderForm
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
          />
        </PageFrame>
      </ScrollArea>
    </AppShell>
  )
}
