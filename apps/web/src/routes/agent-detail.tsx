import { IconArrowLeft } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { Navigate, useNavigate, useParams } from 'react-router'

import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageHeader, PageSection } from '@/components/layout/PageLayout'
import { Sheet } from '@/components/layout/Sheet'
import { AgentRuntimeConfiguration } from '@/components/agents/AgentRuntimeConfiguration'
import { HostedAgentProfile } from '@/components/agents/HostedAgents'
import { hostedAgentPages } from '@/lib/agent-builds-api'
import { useAuth } from '@/components/auth/AuthProvider'
import { KeyValueRow, MicroHeader, RailSectionBar } from '@/components/agents/agent-bits'
import { Badge } from '@/components/ui/badge'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
import { getAgentProfile } from '@/lib/agent-definitions-api'
import { APP_ROUTES, projectAgentsRoute, projectRecentRoute } from '@/lib/app-routes'
import { typographyStyle } from '@/lib/design-system'
import { QUERY_KEYS } from '@/lib/query-policy'

/** Durable project member identity. Runtime conversation happens in a project room. */
export default function AgentDetailPage() {
  const navigate = useNavigate()
  const { agentPublicId, organizationPublicId, projectPublicId } = useParams<{
    agentPublicId?: string
    organizationPublicId?: string
    projectPublicId?: string
  }>()
  const organizationId = organizationPublicId?.trim()
  const projectId = projectPublicId?.trim()
  const publicId = agentPublicId?.trim()
  const { account, isAuthenticated } = useAuth()
  const viewerId = isAuthenticated ? account?.user.id : undefined
  const canLoad = Boolean(viewerId && organizationId && projectId && publicId)

  const definitions = useQuery({
    queryKey: QUERY_KEYS.agentDefinitions.profile(organizationId, projectId, viewerId, publicId),
    queryFn: ({ signal }) => getAgentProfile(organizationId!, projectId!, publicId!, signal),
    enabled: canLoad && !hostedAgentPages(),
    staleTime: 0,
    retry: false,
  })

  if (!organizationId || !projectId) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }
  const agentsRoute = projectAgentsRoute({
    organizationPublicId: organizationId,
    projectPublicId: projectId,
  })
  const chatsRoute = projectRecentRoute({
    organizationPublicId: organizationId,
    projectPublicId: projectId,
  })

  // Never keep sensitive stale data visible after a denied refresh or auth reset.
  const definition = canLoad && !definitions.isError ? definitions.data : undefined

  return (
    <AppShell stageVariant="workbench-columns">
      <Sheet className="min-h-0 min-w-0 flex-1">
        <ScrollArea className="min-h-0 flex-1" viewportClassName="min-h-0">
          <PageFrame pageId="agent-detail">
            {hostedAgentPages() && publicId ? (
              <HostedAgentProfile scope={{ organizationPublicId: organizationId, projectPublicId: projectId }}
                agentId={publicId} key={[viewerId, organizationId, projectId, publicId].join('/')} />
            ) : <>
            <PageHeader
              title={definition?.label || definition?.name || publicId || 'Agent'}
              actions={(
                <>
                  <Button
                    aria-label="Back to agents"
                    className="size-8 rounded-[5px]"
                    onClick={() => navigate(agentsRoute)}
                    size="icon"
                    type="button"
                    variant="ghost"
                  >
                    <IconArrowLeft className="size-4" />
                  </Button>
                  {definition?.personal_memory_backend ? (
                    <Badge className="rounded-[5px]" variant="outline">
                      mem:{definition.personal_memory_backend}
                    </Badge>
                  ) : null}
                </>
              )}
            />
            {definitions.isLoading ? (
              <p className="text-muted-foreground" style={typographyStyle('ui.caption')}>
                Loading agent...
              </p>
            ) : null}

            {definitions.isError ? (
              <Alert variant="destructive">
                <AlertTitle>Agent unavailable</AlertTitle>
                <AlertDescription>
                  <p>{definitions.error instanceof Error ? definitions.error.message : 'The agent could not be loaded.'}</p>
                  <Button className="mt-3" onClick={() => void definitions.refetch()} size="sm" variant="outline">Retry</Button>
                </AlertDescription>
              </Alert>
            ) : null}
            {!definitions.isLoading && !definitions.isError && !definition ? (
              <PageSection treatment="contained" className="p-5">
                <MicroHeader>Agent not found</MicroHeader>
                <p className="mt-2 text-muted-foreground" style={typographyStyle('ui.caption')}>
                  No agent definition matches this id in the current project.
                </p>
                <Button
                  className="mt-4 h-8"
                  onClick={() => navigate(agentsRoute)}
                  type="button"
                  variant="outline"
                >
                  Back to agents
                </Button>
              </PageSection>
            ) : null}

            {definition ? (
              <>
                <PageSection treatment="contained">
                  <RailSectionBar><h2>Identity</h2></RailSectionBar>
                  <div className="divide-y divide-border">
                    <KeyValueRow label="Name" value={definition.name} />
                    <KeyValueRow label="Agent ID" value={definition.public_id} />
                    <KeyValueRow label="Role" value={definition.role} />
                    <KeyValueRow label="Provider" value={definition.provider || '-'} />
                    <KeyValueRow label="Model" value={definition.model || '-'} />
                    <KeyValueRow
                      label="Execution mode"
                      value={definition.harness_id === 'provider-chat'
                        ? 'direct'
                        : definition.harness_id}
                    />
                    <KeyValueRow label="Connection" value={definition.connection_id || '-'} />
                    <KeyValueRow
                      label="Personal memory"
                      value={
                        <span className="break-all font-mono text-xs">
                          {definition.personal_memory_backend || 'local'}
                        </span>
                      }
                    />
                  </div>
                </PageSection>

                <PageSection treatment="contained" aria-label="Agent instructions">
                  <RailSectionBar><h2>Instructions</h2></RailSectionBar>
                  <div className="px-5 py-4">
                    {!definition.access.can_read_instructions ? (
                      <p className="text-muted-foreground">Saved instructions are restricted to project owners and editors.</p>
                    ) : definition.instruction ? (
                      <pre className="whitespace-pre-wrap break-words font-sans text-sm">{definition.instruction}</pre>
                    ) : (
                      <p className="text-muted-foreground">No saved instructions.</p>
                    )}
                  </div>
                </PageSection>

                <PageSection treatment="contained">
                  <RailSectionBar><h2>Runtime configuration</h2></RailSectionBar>
                  {definition.access.can_update_runtime ? <AgentRuntimeConfiguration
                    definition={definition}
                    organizationPublicId={organizationId}
                    projectPublicId={projectId}
                  /> : <p className="px-5 py-4 text-muted-foreground">Only project owners and editors can change this agent's runtime configuration.</p>}
                </PageSection>

                <PageSection treatment="contained">
                  <RailSectionBar><h2>Project room</h2></RailSectionBar>
                  <div className="grid gap-3 px-5 py-4">
                    <p className="text-muted-foreground" style={typographyStyle('ui.caption')}>
                      Open a project chat and invoke this member from the room roster. The same
                      durable agent identity reconnects over the live runtime socket.
                    </p>
                    <Button className="h-8 w-fit" onClick={() => navigate(chatsRoute)} type="button">
                      Open project chats
                    </Button>
                  </div>
                </PageSection>
              </>
            ) : null}
            </>}
          </PageFrame>
        </ScrollArea>
      </Sheet>
    </AppShell>
  )
}
