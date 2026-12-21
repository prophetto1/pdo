import { Navigate, useParams } from 'react-router'

import { HostedAgentProfile } from '@/components/agents/HostedAgents'
import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame } from '@/components/layout/PageLayout'
import { Sheet } from '@/components/layout/Sheet'
import { ScrollArea } from '@/components/ui/scroll-area'
import { APP_ROUTES } from '@/lib/app-routes'

export default function AgentDetailPage() {
  const { agentPublicId, organizationPublicId, projectPublicId } = useParams()
  const organizationId = organizationPublicId?.trim()
  const projectId = projectPublicId?.trim()
  const agentId = agentPublicId?.trim()
  const { account } = useAuth()
  if (!organizationId || !projectId || !agentId) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }
  return (
    <AppShell stageVariant="workbench-columns">
      <Sheet className="min-h-0 min-w-0 flex-1">
        <ScrollArea className="min-h-0 flex-1" viewportClassName="min-h-0">
          <PageFrame pageId="agent-detail">
            <HostedAgentProfile scope={{ organizationPublicId: organizationId, projectPublicId: projectId }}
              agentId={agentId} key={[account?.user.id, organizationId, projectId, agentId].join('/')} />
          </PageFrame>
        </ScrollArea>
      </Sheet>
    </AppShell>
  )
}
