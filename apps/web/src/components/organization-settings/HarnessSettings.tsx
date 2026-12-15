import { useMemo, useState } from 'react'
import { Boxes, Search } from 'lucide-react'
import { Link } from 'react-router'

import { AiConfigurationPageHeader } from '@/components/organization-settings/AiConfigurationPageHeader'
import type { AiConfigurationLinks } from '@/components/organization-settings/ai-configuration-links'
import { settingsStateLabel, useAiSettingsCapabilities, type AiSettingsProject } from '@/hooks/use-ai-settings-project'
import {
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from '@/components/ui/accordion'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { ButtonGroup } from '@/components/ui/button-group'
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty'
import { Field, FieldContent, FieldGroup, FieldTitle } from '@/components/ui/field'
import {
  InputGroup,
  InputGroupAddon,
  InputGroupInput,
} from '@/components/ui/input-group'
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemGroup,
  ItemMedia,
  ItemTitle,
} from '@/components/ui/item'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import type { AgentCapabilityHarness } from '@/lib/agent-capabilities-api'
import { cn } from '@/lib/cn'

type HarnessGroup = {
  id: 'available' | 'unavailable'
  label: string
  harnesses: AgentCapabilityHarness[]
}

function HarnessNavigator({
  harnesses,
  onQueryChange,
  onSelect,
  query,
  selectedHarnessId,
}: {
  harnesses: AgentCapabilityHarness[]
  onQueryChange: (query: string) => void
  onSelect: (harnessId: string) => void
  query: string
  selectedHarnessId: string | null
}) {
  const visible = useMemo(() => {
    const normalized = query.trim().toLocaleLowerCase()
    if (!normalized) return harnesses
    return harnesses.filter((harness) => (
      harness.label.toLocaleLowerCase().includes(normalized)
      || harness.id.toLocaleLowerCase().includes(normalized)
      || harness.provider_ids.some((provider) => provider.toLocaleLowerCase().includes(normalized))
    ))
  }, [harnesses, query])
  const groups = useMemo<HarnessGroup[]>(() => [
    { id: 'available', label: 'Available', harnesses: visible.filter((harness) => harness.available) },
    { id: 'unavailable', label: 'Unavailable', harnesses: visible.filter((harness) => !harness.available) },
  ], [visible])

  return (
    <aside className="flex min-h-0 min-w-0 flex-col border-b border-border bg-sidebar/45 lg:border-r lg:border-b-0">
      <div className="shrink-0 border-b border-border px-3 py-3">
        <div className="mb-2 flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">Harnesses</h2>
          <Badge variant="outline">{harnesses.length}</Badge>
        </div>
        <InputGroup className="h-9 bg-background">
          <InputGroupAddon><Search aria-hidden="true" /></InputGroupAddon>
          <InputGroupInput
            aria-label="Search Harnesses"
            onChange={(event) => onQueryChange(event.currentTarget.value)}
            placeholder="Search"
            value={query}
          />
        </InputGroup>
      </div>
      <ScrollArea className="min-h-0 flex-1">
        <div className="p-2">
          {visible.length === 0 ? (
            <Empty className="min-h-48 border-0 p-4">
              <EmptyHeader><EmptyTitle>{harnesses.length ? 'No matching runtimes' : 'No runtimes reported'}</EmptyTitle>
                {harnesses.length > 0 && <EmptyDescription>Change the search text.</EmptyDescription>}
              </EmptyHeader>
            </Empty>
          ) : (
            <Accordion defaultValue={groups.map((group) => group.id)} multiple>
              {groups.map((group) => (
                <AccordionItem className="border-b-0" key={group.id} value={group.id}>
                  <AccordionTrigger className="px-2 py-2 text-[11px] uppercase tracking-[0.08em] hover:no-underline">
                    <span className="flex items-center gap-2">{group.label}<Badge variant="outline">{group.harnesses.length}</Badge></span>
                  </AccordionTrigger>
                  <AccordionContent className="pb-2">
                    <ItemGroup className="gap-0.5">
                      {group.harnesses.map((harness) => {
                        const active = harness.id === selectedHarnessId
                        return (
                          <Item className="p-0" key={harness.id} size="sm">
                            <Button
                              aria-pressed={active}
                              className={cn(
                                'h-auto min-h-11 w-full justify-start gap-2.5 px-2 py-2 text-left whitespace-normal',
                                active && 'bg-accent text-accent-foreground hover:bg-accent',
                              )}
                              onClick={() => onSelect(harness.id)}
                              type="button"
                              variant="ghost"
                            >
                              <ItemMedia className="size-8 rounded-md border border-border bg-background">
                                <Boxes aria-hidden="true" className="size-4" />
                              </ItemMedia>
                              <ItemContent className="min-w-0 gap-0.5 text-left">
                                <ItemTitle className="max-w-full truncate text-[13px]">{harness.label}</ItemTitle>
                                <ItemDescription className="line-clamp-1 truncate font-mono text-[10px]">{harness.id}</ItemDescription>
                              </ItemContent>
                              <ItemActions>
                                <span
                                  aria-label={harness.available ? 'Available' : 'Unavailable'}
                                  className={cn('size-2 rounded-full', harness.available ? 'bg-emerald-500' : 'bg-muted-foreground/40')}
                                  role="img"
                                />
                              </ItemActions>
                            </Button>
                          </Item>
                        )
                      })}
                    </ItemGroup>
                  </AccordionContent>
                </AccordionItem>
              ))}
            </Accordion>
          )}
        </div>
      </ScrollArea>
    </aside>
  )
}

function RegistryFact({ label, value }: { label: string; value: string }) {
  return (
    <Field className="min-w-0 bg-background p-3">
      <FieldContent className="min-w-0 gap-2">
        <FieldTitle className="text-xs">{label}</FieldTitle>
        <p className="truncate font-mono text-xs" title={value}>{value}</p>
      </FieldContent>
    </Field>
  )
}

function HarnessDetail({
  harness,
  links,
  organizationPublicId,
  projectPublicId,
}: {
  harness: AgentCapabilityHarness | null
  links: Pick<AiConfigurationLinks, 'catalog' | 'serviceRoles'>
  organizationPublicId: string
  projectPublicId: string
}) {
  if (!harness) {
    return (
      <main className="flex min-h-0 min-w-0 flex-1">
        <Empty>
          <EmptyMedia variant="icon"><Boxes aria-hidden="true" /></EmptyMedia>
          <EmptyHeader>
            <EmptyTitle>No Harness selected</EmptyTitle>
            <EmptyDescription>Select a current capability descriptor to inspect it.</EmptyDescription>
          </EmptyHeader>
        </Empty>
      </main>
    )
  }

  const capabilities = Object.entries(harness.capabilities ?? {})

  return (
    <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
      <ScrollArea className="min-h-0 flex-1">
        <div className="space-y-5 p-4 sm:p-6">
          <section className="flex flex-col gap-3 border-b border-border pb-5 lg:flex-row lg:items-start lg:justify-between">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-lg font-semibold">{harness.label}</h2>
                <Badge variant={harness.available ? 'default' : 'outline'}>
                  {harness.available ? 'Available' : 'Unavailable'}
                </Badge>
              </div>
              <p className="mt-2 max-w-4xl text-sm leading-6 text-muted-foreground">
                A Harness determines how work executes. It does not redefine the durable agent, organization authority, credentials, or memory ownership.
              </p>
            </div>
            <ButtonGroup className="shrink-0 flex-wrap">
              <Button asChild variant="outline"><Link to={links.catalog}>AI Catalog</Link></Button>
              <Button asChild variant="outline"><Link to={links.serviceRoles}>Service Roles</Link></Button>
            </ButtonGroup>
          </section>

          <Alert>
            <AlertTitle className="flex flex-wrap items-center gap-2">
              Current compatibility projection
              <Badge variant="outline">Project {projectPublicId}</Badge>
            </AlertTitle>
            <AlertDescription>
              Availability is the current organization/project projection. The API does not yet report immutable Harness revision, artifact digest, run-context schema, or production-closure evidence.
            </AlertDescription>
          </Alert>

          {!harness.available && harness.unavailable_reason ? (
            <Alert variant="destructive">
              <AlertTitle>Not currently executable</AlertTitle>
              <AlertDescription>{harness.unavailable_reason}</AlertDescription>
            </Alert>
          ) : null}

          <Tabs defaultValue="registry">
            <TabsList aria-label="Harness detail views" variant="line">
              <TabsTrigger value="registry">Registry</TabsTrigger>
              <TabsTrigger value="capabilities">Capabilities</TabsTrigger>
              <TabsTrigger value="closure">Production closure</TabsTrigger>
            </TabsList>
            <TabsContent className="pt-3" value="registry">
              <FieldGroup className="grid gap-px overflow-hidden rounded-md border border-border bg-border sm:grid-cols-2 xl:grid-cols-4">
                <RegistryFact label="Harness ID" value={harness.id} />
                <RegistryFact label="Exact revision" value="Not reported" />
                <RegistryFact label="Providers" value={harness.provider_ids.join(', ') || 'None reported'} />
                <RegistryFact label="Connection kinds" value={harness.connection_kinds.join(', ') || 'None reported'} />
              </FieldGroup>
            </TabsContent>
            <TabsContent className="pt-3" value="capabilities">
              {capabilities.length === 0 ? (
                <Empty className="min-h-40 border border-border/60 p-4">
                  <EmptyHeader><EmptyTitle className="text-sm">No capability manifest reported</EmptyTitle><EmptyDescription>The current API returned no structured capability flags.</EmptyDescription></EmptyHeader>
                </Empty>
              ) : (
                <ItemGroup className="divide-y divide-border/70 border-y border-border/70">
                  {capabilities.map(([capability, supported]) => (
                    <Item className="rounded-none px-0 py-3" key={capability}>
                      <ItemContent><ItemTitle>{capability.replaceAll('_', ' ')}</ItemTitle></ItemContent>
                      <ItemActions><Badge variant={supported ? 'secondary' : 'outline'}>{supported ? 'Supported' : 'Not supported'}</Badge></ItemActions>
                    </Item>
                  ))}
                </ItemGroup>
              )}
            </TabsContent>
            <TabsContent className="pt-3" value="closure">
              <Alert>
                <AlertTitle>Closure evidence not in the current contract</AlertTitle>
                <AlertDescription>
                  Immutable revision, artifact digest, run-context schema, isolation and cleanup evidence, and acceptance evidence remain unreported. Availability is not production closure.
                </AlertDescription>
              </Alert>
            </TabsContent>
          </Tabs>
        </div>
      </ScrollArea>
    </main>
  )
}

export function HarnessSettings({
  links,
  organizationPublicId,
  project,
  retryProject,
}: {
  project: AiSettingsProject
  retryProject: () => void
  links: Pick<AiConfigurationLinks, 'catalog' | 'serviceRoles'>
  organizationPublicId: string
}) {
  const [query, setQuery] = useState('')
  const [selectedHarnessId, setSelectedHarnessId] = useState<string | null>(null)
  const { query: catalog, state } = useAiSettingsCapabilities(organizationPublicId, project)
  const harnesses = state === 'ready' ? catalog.data?.harnesses ?? [] : []
  const selectedHarness = harnesses.find((harness) => harness.id === selectedHarnessId) ?? harnesses[0] ?? null
  const availableCount = harnesses.filter((harness) => harness.available).length

  return (
    <section className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden" data-testid="harness-settings">
      <AiConfigurationPageHeader
        description={project.state === 'ready' ? `Runtimes reported for ${project.name}.` : 'Inspect runtimes available to a project.'}
        title="Runtimes"
        trailing={state === 'ready' && (
          <>
          <Badge variant="outline">{harnesses.length} reported</Badge>
          <Badge variant="outline">{availableCount} available</Badge>
          </>
        )}
      />

      {state !== 'ready' ? (
        <Alert className="rounded-none border-x-0 border-t-0" data-settings-read-state={state} role="status">
          <AlertTitle>{settingsStateLabel[state]}</AlertTitle>
          <AlertDescription>{{
            unselected: 'Open Computer from Files or a chat in the project to inspect its runtimes.',
            pending: 'Checking this project’s runtime information.',
            denied: 'This account cannot access the requested project runtime information.',
            unavailable: 'PDO could not load the project runtime information.',
          }[state]}</AlertDescription>
          {state === 'unavailable' && <Button size="sm" variant="outline" onClick={project.state === 'ready' ? () => void catalog.refetch() : retryProject}>Try again</Button>}
        </Alert>
      ) : project.state === 'ready' && (
      <div className="grid min-h-0 flex-1 grid-cols-1 grid-rows-[minmax(14rem,38vh)_minmax(0,1fr)] overflow-hidden lg:grid-cols-[18rem_minmax(0,1fr)] lg:grid-rows-1">
        <HarnessNavigator
          harnesses={harnesses}
          onQueryChange={setQuery}
          onSelect={setSelectedHarnessId}
          query={query}
          selectedHarnessId={selectedHarness?.id ?? null}
        />
        <HarnessDetail
          harness={selectedHarness}
          links={links}
          organizationPublicId={organizationPublicId}
          projectPublicId={project.publicId}
        />
      </div>)}
    </section>
  )
}
