import { useEffect } from 'react'
import { IconPlus, IconSearch } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { Link, Navigate, useLocation, useParams, useSearchParams } from 'react-router'

import { HostedRoster } from '@/components/agents/HostedAgents'
import { hostedAgentPages } from '@/lib/agent-builds-api'
import { AgentCustomizationsBrowser } from '@/components/workbench/AgentCustomizationsBrowser'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageHeader, PageSection } from '@/components/layout/PageLayout'
import {
  resolveAgentCustomizationSection,
  type ProjectCustomizationSection,
} from '@/lib/agent-customizations-route'
import { Sheet } from '@/components/layout/Sheet'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  ToggleGroup,
  ToggleGroupItem,
} from '@/components/ui/toggle-group'
import { listAgentDefinitions, type AgentDefinition } from '@/lib/agent-definitions-api'
import { APP_ROUTES, projectAgentCreateRoute } from '@/lib/app-routes'
import { QUERY_KEYS } from '@/lib/query-policy'
import { resolveRosterView, type AgentsRosterView } from '@/routes/agents-view-data'
import { AgentsGridView, AgentsListView } from '@/routes/agents-views'

/**
 * Agents = durable product definitions only.
 * Identity and private memory are owned by the attached project's .pdo tree.
 * Postgres is the tenant-scoped query and runtime projection.
 * Call model lives on the detail page. CLI/terminal roster is not product identity.
 *
 * Roster presents as a list/grid toggle page (owner-pinned Studio Admin
 * file-manager pattern). Skills and project settings have explicit destinations.
 */
export default function AgentsRosterPage() {
  const { organizationPublicId, projectPublicId } = useParams<{
    organizationPublicId?: string
    projectPublicId?: string
  }>()
  const organizationId = organizationPublicId?.trim()
  const projectId = projectPublicId?.trim()
  const { hash } = useLocation()
  useEffect(() => {
    if (hash === '#agents-customizations-heading') {
      document.getElementById('agents-customizations-heading')?.focus()
    }
  }, [hash, organizationId, projectId])
  const [searchParams, setSearchParams] = useSearchParams()
  const view = resolveRosterView(searchParams.get('view'))
  const section = resolveAgentCustomizationSection(searchParams.get('customizations'))
  const showSettings = searchParams.has('customizations') || hash === '#agents-customizations-heading'
  const handleSectionChange = (next: ProjectCustomizationSection) => {
    const params = new URLSearchParams(searchParams)
    params.set('customizations', next)
    setSearchParams(params, { replace: true })
  }
  const handleViewChange = (next: string | string[]) => {
    const value = Array.isArray(next) ? next[next.length - 1] : next
    if (value !== 'grid' && value !== 'list') return
    const params = new URLSearchParams(searchParams)
    if (value === 'grid') {
      params.delete('view')
    } else {
      params.set('view', value)
    }
    setSearchParams(params, { replace: true })
  }
  const [query, setQuery] = useQueryState()
  const definitions = useQuery({
    queryKey: QUERY_KEYS.agentDefinitions.list(organizationId, projectId),
    queryFn: () => listAgentDefinitions(organizationId!, projectId!),
    enabled: Boolean(organizationId && projectId && !showSettings && !hostedAgentPages()),
  })

  if (!organizationId || !projectId) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }

  const allItems: AgentDefinition[] = definitions.data?.items ?? []
  const needle = query.trim().toLocaleLowerCase()
  const items = needle
    ? allItems.filter((def) =>
        `${def.label}\n${def.name}\n${def.provider}\n${def.model}\n${def.role}`
          .toLocaleLowerCase()
          .includes(needle),
      )
    : allItems
  const createRoute = projectAgentCreateRoute({
    organizationPublicId: organizationId,
    projectPublicId: projectId,
  })

  return (
    <AppShell stageVariant="workbench-columns">
      <Sheet className="min-h-0 min-w-0 flex-1">
        <div className="min-h-0 flex-1 overflow-y-auto">
          <PageFrame pageId="agents">
            {!showSettings && hostedAgentPages() ? (
              <HostedRoster scope={{ organizationPublicId: organizationId, projectPublicId: projectId }}
                view={view} onViewChange={handleViewChange} query={query} setQuery={setQuery} />
            ) : !showSettings ? <>
            <PageHeader
              title="Agents"
              description="Project agents with isolated identity, instructions, and memory under .pdo."
              actions={<Button asChild className="h-8 gap-1.5 rounded-[5px]" size="sm">
                <Link to={createRoute}>
                  <IconPlus className="size-3.5" />
                  New agent
                </Link>
              </Button>}
            />

            <div className="flex flex-col gap-3 xl:flex-row xl:items-center">
              <div className="relative md:max-w-lg xl:flex-1">
                <IconSearch
                  aria-hidden="true"
                  className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground"
                />
                <Input
                  aria-label="Search agents"
                  className="pl-8"
                  onChange={(event) => setQuery(event.currentTarget.value)}
                  placeholder="Search agents…"
                  value={query}
                />
              </div>
              <div className="flex flex-1 flex-wrap items-center gap-2 xl:justify-end">
                <ToggleGroup
                  aria-label="Agent roster view"
                  onValueChange={handleViewChange}
                  size="sm"
                  type="single"
                  value={view}
                  variant="outline"
                >
                  <ToggleGroupItem value="grid">Grid</ToggleGroupItem>
                  <ToggleGroupItem value="list">List</ToggleGroupItem>
                </ToggleGroup>
              </div>
            </div>

            <PageSection className="flex flex-col gap-4" aria-labelledby="agents-roster-heading">
              <div className="flex items-center justify-between">
                <h2 id="agents-roster-heading" className="font-medium text-lg">
                  All agents
                </h2>
                <span className="text-muted-foreground text-sm">
                  {items.length} agent{items.length === 1 ? '' : 's'}
                </span>
              </div>

              {definitions.isLoading ? (
                <div className="rounded-[10px] border border-border bg-card/60 p-4 text-sm text-muted-foreground">
                  Loading agents…
                </div>
              ) : null}

              {definitions.error ? (
                <div className="rounded-[10px] border border-border bg-card/60 p-4 text-sm text-muted-foreground">
                  Agents unavailable ({definitions.error instanceof Error
                    ? definitions.error.message
                    : 'error'}
                  ). Verify the attached project and its .pdo control plane.
                </div>
              ) : null}

              {!definitions.isLoading && !definitions.error && allItems.length === 0 ? (
                <div className="rounded-[10px] border border-border bg-card/60 p-4 text-sm text-muted-foreground">
                  No agents yet.{' '}
                  <Link className="underline underline-offset-2" to={createRoute}>
                    Create one
                  </Link>{' '}
                  with a name, provider, and model.
                </div>
              ) : null}

              {!definitions.isLoading && !definitions.error && allItems.length > 0 && items.length === 0 ? (
                <div className="rounded-[10px] border border-border bg-card/60 p-4 text-sm text-muted-foreground">
                  No agents match “{query}”.
                </div>
              ) : null}

              {!definitions.isLoading && !definitions.error && items.length > 0 ? (
                view === 'grid' ? (
                  <AgentsGridView
                    agents={items}
                    organizationPublicId={organizationId}
                    projectPublicId={projectId}
                  />
                ) : (
                  <AgentsListView
                    agents={items}
                    organizationPublicId={organizationId}
                    projectPublicId={projectId}
                  />
                )
              ) : null}
            </PageSection>

            </> : <PageSection className="grid gap-4" aria-labelledby="agents-customizations-heading">
              <div className="flex items-end justify-between">
                <div>
                  <h1
                    id="agents-customizations-heading"
                    tabIndex={-1}
                    className="font-medium text-lg"
                  >
                    {section === 'skills' ? 'Skills' : 'Project settings'}
                  </h1>
                </div>
              </div>
              <div className="h-[min(720px,70dvh)] overflow-hidden rounded-[10px] border border-border bg-card/40">
                <AgentCustomizationsBrowser
                  navigation={section === 'skills' ? 'section' : 'settings'}
                  onSectionChange={handleSectionChange}
                  organizationPublicId={organizationId}
                  projectPublicId={projectId}
                  section={section}
                />
              </div>
            </PageSection>}
          </PageFrame>
        </div>
      </Sheet>
    </AppShell>
  )
}

function useQueryState(): [string, (value: string) => void] {
  const [searchParams, setSearchParams] = useSearchParams()
  const value = searchParams.get('q') ?? ''
  const setValue = (next: string) => {
    const params = new URLSearchParams(searchParams)
    if (next) {
      params.set('q', next)
    } else {
      params.delete('q')
    }
    setSearchParams(params, { replace: true })
  }
  return [value, setValue]
}
