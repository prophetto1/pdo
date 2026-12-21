import { useState } from 'react'
import { ArrowLeft, ChevronRight, LayoutGrid, List, Pencil, Plus, Search } from 'lucide-react'
import { Link, useNavigate } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { PageHeader, PageSection } from '@/components/layout/PageLayout'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { projectAgentCreateRoute, projectAgentDetailRoute, projectAgentsRoute } from '@/lib/app-routes'
import {
  type AgentBuild, type AgentScope, type AgentSummary, savedAgentModel, useAgentBuild, useAgentRoster,
} from '@/lib/agent-builds-api'
import { useHarnessCatalog, type HarnessChoice } from '@/lib/harness-catalog-api'
import { AgentIcon } from './add-agent/marketplace/agent-icon'
import { HostedAgentBuilder } from './HostedAgentBuilder'

function setupFor(agent: AgentSummary, choices: HarnessChoice[] = []) {
  return choices.find(item => item.harness_id === agent.harness_id && item.provider_key === agent.provider)
}

function setupText(agent: AgentSummary, item?: HarnessChoice) {
  return item ? item.title + ' · ' + item.provider_label
    : agent.harness_id + ' · ' + (agent.provider === 'harness-default' ? 'Harness default' : agent.provider)
}

function Retry({ retry }: { retry: () => void }) {
  return <div role="alert" className="flex flex-wrap items-center gap-3 text-sm">
    Couldn’t open the project’s agents. Check your access or try again.
    <Button variant="outline" size="sm" onClick={retry}>Try again</Button>
  </div>
}

export function HostedRoster({ scope, query, setQuery, view, onViewChange }: {
  scope: AgentScope
  query: string
  setQuery: (value: string) => void
  view: string
  onViewChange: (value: string) => void
}) {
  const roster = useAgentRoster(scope)
  const catalog = useHarnessCatalog(scope.organizationPublicId, scope.projectPublicId)
  const items = roster.data?.items ?? []
  const filtered = items.filter(row => [row.label, row.name, row.description, row.harness_id, row.provider]
    .join(' ').toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))
  const grid = view === 'grid'
  return <>
    <PageHeader title="Agents" actions={
      <div className="flex min-h-[var(--pdo-toolbar-control-height,2rem)] items-center">
        {roster.data?.can_manage && !roster.isError &&
          <Button size="sm" asChild><Link to={projectAgentCreateRoute(scope)}><Plus />New agent</Link></Button>}
      </div>
    } />
    <PageSection className="grid min-w-0 gap-4">
      {roster.isError || roster.isPending || items.length === 0 ? (
        <div className="grid min-h-44 content-center justify-items-center gap-2 rounded-lg border border-dashed px-4 py-6 text-center">
          {roster.isError ? <Retry retry={() => void roster.refetch()} />
            : roster.isPending ? <p role="status" className="text-sm text-muted-foreground">Checking this project’s roster…</p>
            : <>
              <h2 className="text-base font-medium">No agents yet</h2>
              <p className="text-sm text-muted-foreground">{roster.data.can_manage
                ? 'Choose New agent to select a harness and model, then give the agent a name and role.'
                : 'A project owner or editor can create the first agent.'}</p>
            </>}
        </div>
      ) : <>
          <div className="flex items-center gap-1">
            <div className="relative mr-auto min-w-0 max-w-sm flex-1">
              <Search className="absolute left-2.5 top-2 size-4 text-muted-foreground" aria-hidden />
              <Input className="h-8 pl-8" aria-label="Search agents" placeholder="Search agents"
                value={query} onChange={e => setQuery(e.target.value)} />
            </div>
            <Button variant={grid ? 'secondary' : 'ghost'} size="icon" aria-label="Grid view" aria-pressed={grid}
              onClick={() => onViewChange('grid')}><LayoutGrid /></Button>
            <Button variant={!grid ? 'secondary' : 'ghost'} size="icon" aria-label="List view" aria-pressed={!grid}
              onClick={() => onViewChange('list')}><List /></Button>
          </div>
          {!filtered.length && <p className="text-sm text-muted-foreground">No agents match your search.</p>}
          <div className="@container">
            <div className={grid ? 'grid gap-3 @min-[620px]:grid-cols-2 @min-[961px]:grid-cols-3' : 'divide-y border-y'}>
              {filtered.map(agent => {
                const item = setupFor(agent, catalog.data?.items)
                return <Link key={agent.agent_id} data-testid="hosted-agent"
                  to={projectAgentDetailRoute({ ...scope, agentPublicId: agent.agent_id })}
                  className={'group flex min-w-0 items-center gap-3 px-3 text-sm hover:bg-muted/50 ' +
                    (grid ? 'rounded-lg border py-4' : 'py-2.5')}>
                  <AgentIcon icon={item?.icon ?? agent.harness_id} size={grid ? 36 : 26} />
                  <div className="grid min-w-0 flex-1 gap-0.5">
                    <span className="truncate font-medium">{agent.label}</span>
                    <span className="truncate text-xs text-muted-foreground">@{agent.name}</span>
                    <span className="truncate text-xs text-muted-foreground">{setupText(agent, item)}</span>
                  </div>
                  <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                </Link>
              })}
            </div>
          </div>
        </>}
    </PageSection>
  </>
}

export function HostedAgentForm({ scope, original, onCancel, onSaved }: {
  scope: AgentScope; original?: AgentBuild; onCancel: () => void; onSaved?: () => void
}) {
  const { account } = useAuth()
  const roster = useAgentRoster(scope)
  const catalog = useHarnessCatalog(scope.organizationPublicId, scope.projectPublicId)
  const organization = useHarnessCatalog(scope.organizationPublicId)
  const navigate = useNavigate()
  if ((!roster.data && roster.isError) || (!original && !catalog.data && catalog.isError)) return <Retry retry={() => {
    void roster.refetch()
    void catalog.refetch()
  }} />
  if (!roster.data || (!original && !catalog.data)) return <p role="status">Loading project setups…</p>
  if (!roster.data.can_manage || (!original && !catalog.data?.can_manage)) return <div className="grid justify-items-start gap-4">
    <p role="alert">Only project owners and editors can change agents.</p>
    <Button onClick={onCancel} variant="outline">Back</Button>
  </div>
  if (!original && !organization.data && !organization.isError) return <p role="status">Loading organization setups…</p>
  if (!original && organization.isError && !catalog.data?.items.length) return <Retry retry={() => void organization.refetch()} />
  const setupStatus = catalog.data ? undefined : catalog.isError ? 'unavailable' : 'loading'
  return <HostedAgentBuilder
    key={[account?.user.id, scope.organizationPublicId, scope.projectPublicId, original?.agent_id].join('/')}
    scope={scope} original={original} choices={catalog.data?.items ?? []}
    setupStatus={setupStatus} onRetrySetups={() => { void catalog.refetch(); void organization.refetch() }}
    organizationChoices={organization.data?.can_manage ? organization.data.items : []}
    roster={roster.data.items} onCancel={onCancel} onSaved={agentId => {
      if (onSaved) onSaved()
      else navigate(projectAgentDetailRoute({ ...scope, agentPublicId: agentId }), { replace: true })
    }} />
}

export function HostedAgentProfile({ scope, agentId }: { scope: AgentScope; agentId: string }) {
  const profile = useAgentBuild(scope, agentId)
  const roster = useAgentRoster(scope)
  const catalog = useHarnessCatalog(scope.organizationPublicId, scope.projectPublicId)
  const [editing, setEditing] = useState<AgentBuild>()
  const agent = profile.data
  const pair = agent && setupFor(agent, catalog.data?.items)
  const bindingAvailable = agent?.schema_version === 2
    ? Boolean(pair?.enabled && pair.setup?.id === agent.runtime_setup.setup_id)
    : Boolean(pair?.enabled)
  if (editing?.agent_id === agentId && editing.organization_public_id === scope.organizationPublicId
      && editing.project_public_id === scope.projectPublicId) return <HostedAgentForm scope={scope} original={editing} onCancel={() => setEditing(undefined)}
    onSaved={() => setEditing(undefined)} />
  return <>
    <Link className="inline-flex items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
      to={projectAgentsRoute(scope)}><ArrowLeft className="size-3.5" />Agents</Link>
    {profile.isError ? <Retry retry={() => void profile.refetch()} />
      : !agent ? <p role="status">Opening agent…</p>
      : <>
        <PageHeader title={<span className="break-words">{agent.label}</span>}
          description={<span className="break-all">@{agent.name}</span>}
          actions={roster.data?.can_manage &&
            <Button size="sm" onClick={() => setEditing(agent)}><Pencil />Edit agent</Button>} />
        <PageSection className="grid min-w-0 gap-5 text-sm">
          <div className="flex min-w-0 items-center gap-3 border-y py-3">
            <AgentIcon icon={pair?.icon ?? agent.harness_id} size={36} />
            <div className="min-w-0">
              <div className="font-medium">{setupText(agent, agent.schema_version === 1 || bindingAvailable ? pair : undefined)}</div>
              <div className="text-sm" data-testid="saved-agent-model">{savedAgentModel(agent)}</div>
              <div className="text-xs text-muted-foreground">Account setup deferred · Private memory policy</div>
            </div>
          </div>
          {catalog.isError ? <div className="flex items-center gap-2">
            <p role="status">Couldn’t load available setups.</p>
            <Button size="sm" variant="outline" onClick={() => void catalog.refetch()}>Try again</Button>
          </div> : catalog.data && !bindingAvailable && <p role="status">
            This saved choice is unavailable for new agent setup changes.
          </p>}
          <div className="grid gap-1.5">
            <h2 className="font-medium capitalize">{agent.role}</h2>
            <p className="whitespace-pre-wrap break-words text-muted-foreground">
              {agent.description || 'No description yet.'}</p>
          </div>
          <div className="grid gap-1.5">
            <h2 className="font-medium">Instructions</h2>
            <p data-testid="saved-instructions" className="whitespace-pre-wrap break-words leading-6">
              {agent.instructions || 'No instructions yet.'}</p>
          </div>
          <details className="border-t pt-3 text-xs text-muted-foreground">
            <summary className="cursor-pointer">Saved in this project</summary>
            <div className="grid gap-1 break-all py-2 font-mono">
              <span>Agent ID {agent.agent_id}</span><span>Revision {agent.revision_id}</span>
            </div>
          </details>
        </PageSection>
      </>}
  </>
}
