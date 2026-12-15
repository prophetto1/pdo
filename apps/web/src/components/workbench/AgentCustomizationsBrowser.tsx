import { useQuery } from '@tanstack/react-query'
import {
  Bot,
  Database,
  FileText,
  Home,
  Lightbulb,
  Plug,
  Puzzle,
  Server,
  Terminal,
  Wrench,
  type LucideIcon,
} from 'lucide-react'
import { memo, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Separator } from '@/components/ui/separator'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { ProjectSkillHub } from '@/components/workbench/ProjectSkillHub'
import { projectAgentCreateRoute } from '@/lib/app-routes'
import { cn } from '@/lib/cn'
import {
  DEFAULT_PROJECT_CUSTOMIZATION_SECTION,
  PROJECT_CUSTOMIZATION_SECTIONS,
  type ProjectCustomizationSection,
} from '@/lib/agent-customizations-route'
import { errorMessage } from '@/lib/pdo-api'
import {
  getProjectCustomizationSection,
  listProjectCustomizationSections,
  type ProjectCustomizationItem,
} from '@/lib/project-customizations-api'
import { QUERY_KEYS } from '@/lib/query-policy'
import { ADMIN_AI_ROUTES } from '@/lib/admin-ai-routes'

export type {
  ProjectCustomizationSection,
} from '@/lib/agent-customizations-route'

export const AGENT_CUSTOMIZATION_NAV_ITEMS: ReadonlyArray<{
  /** Stable renderer-neutral icon key consumed outside this modal. */
  icon: string
  id: ProjectCustomizationSection
  label: string
}> = [
  { id: 'overview', label: 'Overview', icon: 'home' },
  { id: 'agents', label: 'Agents', icon: 'bot' },
  { id: 'skills', label: 'Skills', icon: 'lightbulb' },
  { id: 'instructions', label: 'Instructions', icon: 'description' },
  { id: 'memory', label: 'Memory', icon: 'database' },
  { id: 'hooks', label: 'Hooks', icon: 'bolt' },
  { id: 'mcp', label: 'MCP Servers', icon: 'dns' },
  { id: 'plugins', label: 'Plugins', icon: 'extension' },
  { id: 'tools', label: 'Tools', icon: 'build' },
  { id: 'harness', label: 'Harness', icon: 'terminal' },
] as const

const AGENT_CUSTOMIZATION_ICONS: Readonly<Record<ProjectCustomizationSection, LucideIcon>> = {
  overview: Home,
  agents: Bot,
  skills: Lightbulb,
  instructions: FileText,
  memory: Database,
  hooks: Plug,
  mcp: Server,
  plugins: Puzzle,
  tools: Wrench,
  harness: Terminal,
}

const DEFAULT_NAV_ITEM = AGENT_CUSTOMIZATION_NAV_ITEMS[0]!
const SECTION_ID_SET = new Set<string>(PROJECT_CUSTOMIZATION_SECTIONS)
const SKELETON_KEYS = ['sk-0', 'sk-1', 'sk-2', 'sk-3', 'sk-4'] as const

function resolveCustomizationSection(
  section: ProjectCustomizationSection | string | undefined,
): ProjectCustomizationSection {
  if (typeof section === 'string' && SECTION_ID_SET.has(section)) {
    return section as ProjectCustomizationSection
  }
  return DEFAULT_PROJECT_CUSTOMIZATION_SECTION
}

function originLabel(origin: ProjectCustomizationItem['origin']) {
  switch (origin) {
    case 'pdo-agent':
      return 'Agent'
    case 'pdo-project':
      return 'Project'
    case 'agent-declaration':
      return 'Declared'
    default:
      return origin
  }
}

function rowSearchBlob(row: ProjectCustomizationItem) {
  return `${row.name}\n${row.description}\n${row.group}`
}

const AgentRow = memo(function AgentRow({
  row,
}: {
  row: ProjectCustomizationItem
}) {
  const initial = (row.name.trim().charAt(0) || 'A').toUpperCase()
  return (
    <div
      className="group flex min-w-0 items-start gap-3 rounded-lg border border-border/70 bg-card/40 px-3 py-2.5 transition-colors hover:border-border hover:bg-muted/40"
      data-testid={`customization-agent-row-${row.id}`}
      role="listitem"
    >
      <div
        aria-hidden="true"
        className="mt-0.5 flex size-9 shrink-0 items-center justify-center rounded-md bg-primary/10 text-sm font-semibold text-primary"
      >
        {initial}
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <span className="truncate text-sm font-medium text-foreground">
            {row.name}
          </span>
          <Badge className="h-5 px-1.5 text-[10px] font-normal" variant="secondary">
            {originLabel(row.origin)}
          </Badge>
          {row.group ? (
            <span className="truncate text-[11px] text-muted-foreground">
              {row.group}
            </span>
          ) : null}
        </div>
        {row.description ? (
          <p className="mt-0.5 line-clamp-2 break-words text-xs leading-relaxed text-muted-foreground">
            {row.description}
          </p>
        ) : (
          <p className="mt-0.5 text-xs text-muted-foreground/70">No description</p>
        )}
        {row.relative_path ? (
          <p className="mt-1 truncate font-mono text-[10px] text-muted-foreground/80">
            {row.relative_path}
          </p>
        ) : null}
      </div>
    </div>
  )
})

const GenericRow = memo(function GenericRow({
  icon: Icon,
  row,
}: {
  icon: LucideIcon
  row: ProjectCustomizationItem
}) {
  return (
    <div
      className="flex min-w-0 items-start gap-3 rounded-lg border border-border/60 px-3 py-2 transition-colors hover:bg-muted/35"
      role="listitem"
    >
      <div className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground">
        <Icon aria-hidden="true" className="size-4" />
      </div>
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium text-foreground">{row.name}</div>
        {row.description ? (
          <p className="mt-0.5 line-clamp-2 break-words text-xs text-muted-foreground">
            {row.description}
          </p>
        ) : null}
      </div>
    </div>
  )
})

export function AgentCustomizationsBrowser({
  navigation = 'all',
  onCreateAgent,
  onSectionChange,
  organizationPublicId,
  projectPublicId,
  section = DEFAULT_PROJECT_CUSTOMIZATION_SECTION,
}: {
  navigation?: 'all' | 'settings' | 'section'
  /** Optional override; defaults to navigating to the project create-agent route. */
  onCreateAgent?: () => void
  onSectionChange: (section: ProjectCustomizationSection) => void
  organizationPublicId: string
  projectPublicId: string
  section?: ProjectCustomizationSection
}) {
  const [query, setQuery] = useState('')
  const navigate = useNavigate()
  const handleCreateAgent = onCreateAgent ?? (() => {
    navigate(projectAgentCreateRoute({ organizationPublicId, projectPublicId }))
  })
  const resolvedSection = resolveCustomizationSection(section)
  const activeItem =
    AGENT_CUSTOMIZATION_NAV_ITEMS.find((item) => item.id === resolvedSection) ??
    DEFAULT_NAV_ITEM
  const ActiveIcon = AGENT_CUSTOMIZATION_ICONS[activeItem.id] ?? Bot
  const isAgentsSection = resolvedSection === 'agents'
  const isSkillsSection = resolvedSection === 'skills'

  // Reset search when the modal closes or the section changes (single ownership).
  useEffect(() => {
    if (!open) setQuery('')
  }, [open])

  useEffect(() => {
    setQuery('')
  }, [resolvedSection])

  const hasProjectScope = Boolean(organizationPublicId && projectPublicId)
  const indexQuery = useQuery({
    queryKey: QUERY_KEYS.projectCustomizations.index(
      organizationPublicId,
      projectPublicId,
    ),
    queryFn: () =>
      listProjectCustomizationSections(organizationPublicId, projectPublicId),
    enabled: hasProjectScope,
    refetchOnWindowFocus: false,
    staleTime: 30_000,
  })
  const sectionQuery = useQuery({
    queryKey: QUERY_KEYS.projectCustomizations.section(
      organizationPublicId,
      projectPublicId,
      resolvedSection,
    ),
    queryFn: () =>
      getProjectCustomizationSection(
        organizationPublicId,
        projectPublicId,
        resolvedSection,
      ),
    enabled: hasProjectScope,
    refetchOnWindowFocus: isSkillsSection,
    staleTime: isSkillsSection ? 0 : 15_000,
  })

  const rows = sectionQuery.data?.items ?? []
  const filteredRows = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase()
    if (!needle) return rows
    return rows.filter((row) => rowSearchBlob(row).toLocaleLowerCase().includes(needle))
  }, [query, rows])

  const groupedRows = useMemo(() => {
    if (isAgentsSection) return null
    const order: string[] = []
    const byGroup = new Map<string, ProjectCustomizationItem[]>()
    for (const row of filteredRows) {
      const key = row.group
      const bucket = byGroup.get(key)
      if (bucket) {
        bucket.push(row)
      } else {
        byGroup.set(key, [row])
        order.push(key)
      }
    }
    return order.map((group) => ({
      group,
      rows: byGroup.get(group) ?? [],
    }))
  }, [filteredRows, isAgentsSection])

  const counts = useMemo(() => {
    const next: Partial<Record<ProjectCustomizationSection, number>> = {}
    for (const summary of indexQuery.data?.sections ?? []) {
      if (!SECTION_ID_SET.has(summary.id)) continue
      next[summary.id as ProjectCustomizationSection] = summary.count
    }
    return next
  }, [indexQuery.data])

  const isLoading = hasProjectScope && (indexQuery.isLoading || sectionQuery.isLoading)
  const loadError = !hasProjectScope
    ? new Error('The active project scope is unavailable.')
    : (sectionQuery.error ?? indexQuery.error)
  const selectedSection = sectionQuery.data
  const canCreateAgent = Boolean(isAgentsSection && selectedSection?.can_create)
  const resultSummary =
    filteredRows.length > 0
      ? ` · ${filteredRows.length}${query ? ` match${filteredRows.length === 1 ? '' : 'es'}` : ''}`
      : ''

  return (
    <div
      className="@container/customizations flex h-full min-h-0 min-w-0 overflow-hidden"
      data-testid="project-customizations-browser"
    >
      <Tabs
        className="h-full min-h-0 w-full min-w-0 flex-row items-stretch gap-0"
        onValueChange={(nextSection) => {
          onSectionChange(resolveCustomizationSection(nextSection))
        }}
        orientation="vertical"
        value={resolvedSection}
      >
        {navigation !== 'section' && <TabsList
          aria-label="Project customizations"
          className={cn(
            // Full-height rail: beat tabs.tsx vertical `h-fit` so the sidebar
            // is one continuous surface (not half dialog / half list paint).
            'h-full min-h-0 w-12 shrink-0 self-stretch justify-start gap-0.5 overflow-y-auto rounded-none @xl/customizations:w-48',
            'border-r border-border bg-muted/40 px-1 py-2 @xl/customizations:px-2',
            'group-data-[orientation=vertical]/tabs:h-full group-data-[orientation=vertical]/tabs:min-h-full',
          )}
          variant="line"
        >
          {AGENT_CUSTOMIZATION_NAV_ITEMS.filter((item) => navigation !== 'settings' || item.id !== 'skills').map((item) => {
            const label = navigation === 'settings' && item.id === 'agents' ? 'Agent declarations' : item.label
            const count = counts[item.id]
            const Icon = AGENT_CUSTOMIZATION_ICONS[item.id]
            return (
              <TabsTrigger
                aria-label={label}
                className={cn(
                  // TabsTrigger defaults to `h-[calc(100%-1px)]`; explicitly
                  // size menu rows or the first item consumes the whole rail.
                  'h-8 min-h-8 w-full flex-none justify-start rounded-md px-2 text-xs active:scale-95',
                  // Active chip must sit above the muted rail, not match it.
                  'data-active:bg-background data-active:text-foreground data-active:shadow-none',
                )}
                key={item.id}
                title={label}
                value={item.id}
              >
                <Icon aria-hidden="true" className="size-3.5 shrink-0 opacity-80" />
                <span className="hidden min-w-0 flex-1 truncate text-left @xl/customizations:block">{label}</span>
                {count != null ? (
                  <span className="ml-1 hidden tabular-nums text-[10px] text-muted-foreground @xl/customizations:inline">
                    {count}
                  </span>
                ) : null}
              </TabsTrigger>
            )
          })}
        </TabsList>}

        <TabsContent
          className="flex min-h-0 min-w-0 flex-1 flex-col bg-background"
          value={resolvedSection}
        >
          {isSkillsSection ? (
            <ProjectSkillHub
              error={loadError}
              items={rows}
              key={JSON.stringify([organizationPublicId, projectPublicId])}
              loading={isLoading || sectionQuery.isFetching}
              organizationPublicId={organizationPublicId}
              projectPublicId={projectPublicId}
              retry={() => {
                void indexQuery.refetch()
                void sectionQuery.refetch()
              }}
            />
          ) : <div className="flex h-full min-h-0 min-w-0 flex-col bg-background">
            <div className="flex min-w-0 shrink-0 flex-wrap items-center gap-2 border-b border-border px-4 py-2.5">
              <div className="w-full min-w-0 @4xl/customizations:w-auto @4xl/customizations:flex-1">
                <h2 className="truncate text-sm font-semibold text-foreground">
                  {activeItem.label}
                </h2>
                <p
                  aria-live="polite"
                  className="truncate text-[11px] text-muted-foreground"
                >
                  {isAgentsSection
                    ? 'Durable agents for this project'
                    : 'Project control-plane assets'}
                  {resultSummary ? (
                    <span className="text-muted-foreground/80">{resultSummary}</span>
                  ) : null}
                </p>
              </div>
              <Input
                aria-label={`Search ${activeItem.label}`}
                className="h-8 w-full min-w-0 @xl/customizations:w-60"
                onChange={(event) => setQuery(event.currentTarget.value)}
                placeholder={`Search ${activeItem.label.toLocaleLowerCase()}…`}
                value={query}
              />
              {canCreateAgent ? (
                <Button
                  className="h-8 shrink-0 active:scale-95"
                  onClick={handleCreateAgent}
                  size="sm"
                  type="button"
                >
                  New agent
                </Button>
              ) : null}
              {isAgentsSection ? (
                <Button asChild className="h-8 shrink-0 active:scale-95" size="sm" variant="outline">
                  <Link to={ADMIN_AI_ROUTES.catalog}>
                    Models
                  </Link>
                </Button>
              ) : null}
            </div>

            <ScrollArea className="min-h-0 flex-1" viewportClassName="px-4 py-3">
              {isLoading ? (
                <div
                  aria-busy="true"
                  aria-label={`Loading ${activeItem.label.toLocaleLowerCase()}`}
                  className="grid grid-cols-1 gap-2"
                >
                  {SKELETON_KEYS.map((key) => (
                    <div
                      className="flex items-start gap-3 rounded-lg border border-border/50 px-3 py-2.5"
                      key={key}
                    >
                      <Skeleton className="size-9 shrink-0 rounded-md" />
                      <div className="min-w-0 flex-1 space-y-2">
                        <Skeleton className="h-3.5 w-40 max-w-full" />
                        <Skeleton className="h-3 w-64 max-w-full" />
                      </div>
                    </div>
                  ))}
                </div>
              ) : loadError || !selectedSection ? (
                <Alert variant="destructive">
                  <AlertTitle>Could not load {activeItem.label.toLocaleLowerCase()}</AlertTitle>
                  <AlertDescription>
                    {errorMessage(
                      loadError ?? new Error('The customization response was unavailable.'),
                    )}
                  </AlertDescription>
                </Alert>
              ) : !selectedSection.supported ? (
                <Alert>
                  <ActiveIcon aria-hidden="true" />
                  <AlertTitle>{activeItem.label} are not supported yet</AlertTitle>
                  <AlertDescription>
                    {selectedSection.message ??
                      `This project does not define ${activeItem.label.toLocaleLowerCase()}.`}
                  </AlertDescription>
                </Alert>
              ) : filteredRows.length === 0 ? (
                <div className="flex min-h-[min(320px,50dvh)] flex-1 items-center justify-center px-6">
                  <p className="max-w-sm text-center text-sm text-muted-foreground">
                    {query
                      ? `No matches for “${query}”.`
                      : isAgentsSection
                        ? 'No agents yet. Use New agent to create one.'
                        : `No ${activeItem.label.toLocaleLowerCase()} yet.`}
                  </p>
                </div>
              ) : isAgentsSection ? (
                <div className="grid grid-cols-1 gap-2" role="list">
                  {filteredRows.map((row) => (
                    <AgentRow key={row.id} row={row} />
                  ))}
                </div>
              ) : (
                <div className="grid grid-cols-1 gap-4" role="list">
                  {(groupedRows ?? []).map(({ group, rows: groupRows }) => (
                    <section className="grid min-w-0 grid-cols-1 gap-1.5" key={group || 'default'}>
                      {group ? (
                        <div className="flex items-center gap-2 px-0.5">
                          <h3 className="text-[11px] font-medium tracking-wide text-muted-foreground uppercase">
                            {group}
                          </h3>
                          <Separator className="flex-1" />
                          <span className="text-[10px] tabular-nums text-muted-foreground">
                            {groupRows.length}
                          </span>
                        </div>
                      ) : null}
                      <div className="grid grid-cols-1 gap-1.5">
                        {groupRows.map((row) => (
                          <GenericRow icon={ActiveIcon} key={row.id} row={row} />
                        ))}
                      </div>
                    </section>
                  ))}
                </div>
              )}
            </ScrollArea>
          </div>}
        </TabsContent>
      </Tabs>
    </div>
  )
}
