import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Braces, Search, ShieldX, Workflow } from 'lucide-react'

import { AiConfigurationPageHeader } from '@/components/organization-settings/AiConfigurationPageHeader'
import { listAllCapabilityTargets } from '@/components/organization-settings/organization-ai-catalog-data'
import {
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from '@/components/ui/accordion'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useAssignServiceRole, useClearServiceRole, useServiceRoles } from '@/hooks/use-service-roles'
import type {
  CatalogTarget,
  CatalogTargetSummary,
  ServiceRoleItemView,
} from '@/lib/organization-ai-api'
import { cn } from '@/lib/cn'
import { notify } from '@/lib/notify'
import { errorMessage } from '@/lib/pdo-api'

type EligibleTarget = {
  connection: CatalogTargetSummary['connections'][number]
  key: string
  label: string
  target: CatalogTarget
}

type RoleGroup = {
  id: 'ready' | 'attention'
  label: string
  roles: readonly ServiceRoleItemView[]
}

function technicalTargetLabel(target: CatalogTarget) {
  if (target.capability === 'llm') {
    return `${target.provider_id}/${target.model_id}${target.variant_id ? `#${target.variant_id}` : ''}`
  }
  if (target.capability === 'stt') {
    return `${target.provider_id}/${target.service_id}/${target.model_id}`
  }
  return `${target.provider_id}/${target.service_id}/${target.model_id}/${target.voice_id}`
}

function candidateKey(connectionPublicId: string, target: CatalogTarget) {
  return `${connectionPublicId}:${JSON.stringify(target)}`
}

function assignmentKey(item: ServiceRoleItemView) {
  return item.assignment
    ? candidateKey(item.assignment.connection_public_id, item.assignment.target)
    : ''
}

function eligibleCandidates(item: ServiceRoleItemView, targets: ReadonlyArray<CatalogTargetSummary>) {
  const requiresVoice = item.definition.required_readiness === 'voice_verified'
  const candidates: EligibleTarget[] = []
  for (const summary of targets) {
    const readiness = requiresVoice
      ? summary.readiness.voice_verified
      : summary.readiness.runtime_verified
    if (!summary.packaged || !summary.policy?.enabled || !readiness) continue
    for (const connection of summary.connections) {
      if (!connection.enabled || connection.status !== 'connected') continue
      candidates.push({
        connection,
        key: candidateKey(connection.public_id, summary.target),
        label: `${technicalTargetLabel(summary.target)} · ${connection.label}`,
        target: summary.target,
      })
    }
  }
  return candidates
}

function RegistryFact({ label, value }: { label: string; value: string }) {
  return (
    <Field className="min-w-0 bg-background p-3">
      <FieldContent className="min-w-0 gap-2">
        <FieldTitle className="text-xs">{label}</FieldTitle>
        <p className="truncate font-mono text-xs text-muted-foreground" title={value}>{value}</p>
      </FieldContent>
    </Field>
  )
}

function RoleNavigator({
  onSelect,
  roles,
  selectedRoleId,
}: {
  onSelect: (roleId: string) => void
  roles: readonly ServiceRoleItemView[]
  selectedRoleId: string | null
}) {
  const groups = useMemo<RoleGroup[]>(() => [
    {
      id: 'ready',
      label: 'Ready',
      roles: roles.filter((role) => role.resolution.eligible),
    },
    {
      id: 'attention',
      label: 'Needs attention',
      roles: roles.filter((role) => !role.resolution.eligible),
    },
  ], [roles])

  return (
    <aside className="flex min-h-0 min-w-0 flex-col border-b border-border bg-sidebar/45 lg:border-r lg:border-b-0">
      <div className="flex shrink-0 items-center justify-between border-b border-border px-3 py-3">
        <h2 className="text-sm font-semibold">Responsibilities</h2>
        <Badge variant="outline">{roles.length}</Badge>
      </div>
      <ScrollArea className="min-h-0 flex-1">
        <div className="p-2">
          <Accordion defaultValue={groups.map((group) => group.id)} multiple>
            {groups.map((group) => (
              <AccordionItem className="border-b-0" key={group.id} value={group.id}>
                <AccordionTrigger className="px-2 py-2 text-[11px] uppercase tracking-[0.08em] hover:no-underline">
                  <span className="flex items-center gap-2">{group.label}<Badge variant="outline">{group.roles.length}</Badge></span>
                </AccordionTrigger>
                <AccordionContent className="pb-2">
                  <ItemGroup className="gap-0.5">
                    {group.roles.map((role) => {
                      const active = role.definition.role_id === selectedRoleId
                      return (
                        <Item className="p-0" key={role.definition.role_id} size="sm">
                          <Button
                            aria-pressed={active}
                            className={cn(
                              'h-auto min-h-11 w-full justify-start gap-2.5 px-2 py-2 text-left whitespace-normal',
                              active && 'bg-accent text-accent-foreground hover:bg-accent',
                            )}
                            onClick={() => onSelect(role.definition.role_id)}
                            type="button"
                            variant="ghost"
                          >
                            <ItemMedia className="size-8 rounded-md border border-border bg-background">
                              <Workflow aria-hidden="true" className="size-4" />
                            </ItemMedia>
                            <ItemContent className="min-w-0 gap-0.5 text-left">
                              <ItemTitle className="max-w-full truncate text-[13px]">{role.definition.display_name}</ItemTitle>
                              <ItemDescription className="line-clamp-1 truncate font-mono text-[10px]">
                                {role.definition.capability.toUpperCase()} · {role.definition.role_id}
                              </ItemDescription>
                            </ItemContent>
                            <ItemActions>
                              <span
                                aria-label={role.resolution.eligible ? 'Ready' : role.assignment ? 'Unavailable' : 'Unassigned'}
                                className={cn('size-2 rounded-full', role.resolution.eligible ? 'bg-emerald-500' : 'bg-amber-500')}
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
        </div>
      </ScrollArea>
    </aside>
  )
}

function RoleDetail({
  item,
  organizationPublicId,
}: {
  item: ServiceRoleItemView | null
  organizationPublicId: string
}) {
  const [query, setQuery] = useState('')
  const [selection, setSelection] = useState(item ? assignmentKey(item) : '')
  const targets = useQuery({
    queryKey: [
      'organization-ai',
      organizationPublicId,
      'complete-role-targets',
      item?.definition.capability ?? null,
    ],
    queryFn: () => listAllCapabilityTargets(
      organizationPublicId,
      item!.definition.capability,
    ),
    enabled: Boolean(item),
    staleTime: 30_000,
  })
  const assign = useAssignServiceRole(organizationPublicId)
  const clear = useClearServiceRole(organizationPublicId)
  const candidates = useMemo(
    () => item ? eligibleCandidates(item, targets.data ?? []) : [],
    [item, targets.data],
  )
  const normalizedQuery = query.trim().toLocaleLowerCase()
  const visibleCandidates = candidates.filter((candidate) => (
    !normalizedQuery || candidate.label.toLocaleLowerCase().includes(normalizedQuery)
  ))
  const selectedCandidate = candidates.find((candidate) => candidate.key === selection)
  const currentAssignmentKey = item ? assignmentKey(item) : ''

  useEffect(() => {
    setQuery('')
    setSelection(item ? assignmentKey(item) : '')
  }, [item])

  if (!item) {
    return (
      <main className="flex min-h-0 min-w-0 flex-1">
        <Empty>
          <EmptyMedia variant="icon"><Workflow aria-hidden="true" /></EmptyMedia>
          <EmptyHeader><EmptyTitle>No Service Role selected</EmptyTitle><EmptyDescription>Select a responsibility to inspect its assignment.</EmptyDescription></EmptyHeader>
        </Empty>
      </main>
    )
  }

  async function save() {
    const currentItem = item
    if (!currentItem || !selectedCandidate) return
    try {
      await assign.mutateAsync({
        roleId: currentItem.definition.role_id,
        input: {
          connection_public_id: selectedCandidate.connection.public_id,
          expected_version: currentItem.assignment?.version ?? 0,
          settings: {},
          target: selectedCandidate.target,
        },
      })
      notify.success(`${currentItem.definition.display_name} assigned.`)
    } catch (error) {
      notify.error(errorMessage(error))
    }
  }

  return (
    <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
      <ScrollArea className="min-h-0 flex-1">
        <div className="space-y-5 p-4 sm:p-6">
          <section className="flex flex-col gap-3 border-b border-border pb-5 lg:flex-row lg:items-start lg:justify-between">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-lg font-semibold">{item.definition.display_name}</h2>
                <Badge variant="secondary">{item.definition.capability.toUpperCase()}</Badge>
                <Badge variant={item.resolution.eligible ? 'default' : 'outline'}>
                  {item.resolution.eligible ? 'Ready' : item.assignment ? 'Unavailable' : 'Unassigned'}
                </Badge>
              </div>
              <p className="mt-2 max-w-4xl text-sm leading-6 text-muted-foreground">{item.definition.purpose}</p>
              <p className="mt-1 font-mono text-[11px] text-muted-foreground">{item.definition.role_id}</p>
            </div>
            <div className="text-xs text-muted-foreground lg:text-right">
              <p>{item.definition.required_readiness.replaceAll('_', ' ')}</p>
              <p className="mt-1">Definition {item.definition.definition_revision}</p>
            </div>
          </section>

          <Alert>
            <AlertTitle>Responsibility, not identity</AlertTitle>
            <AlertDescription>
              This assignment selects the provider target for a fixed PDO function. It does not create a durable agent or replace that agent’s identity and memory.
            </AlertDescription>
          </Alert>

          <FieldGroup className="grid gap-px overflow-hidden rounded-md border border-border bg-border sm:grid-cols-2 xl:grid-cols-4">
            <RegistryFact label="Provider target" value={item.assignment ? technicalTargetLabel(item.assignment.target) : 'Unassigned'} />
            <RegistryFact label="Harness" value="Not reported by current role API" />
            <RegistryFact label="Tools" value="Not reported by current role API" />
            <RegistryFact label="Voice Profile" value="Not reported by current role API" />
          </FieldGroup>

          <Tabs defaultValue="configuration">
            <TabsList aria-label="Service Role detail views" variant="line">
              <TabsTrigger value="configuration">Configuration</TabsTrigger>
              <TabsTrigger value="manifest">Resolved manifest</TabsTrigger>
            </TabsList>
            <TabsContent className="space-y-4 pt-3" value="configuration">
              <div className="grid gap-4 rounded-md bg-muted/45 p-4">
                <Field>
                  <FieldTitle>Find an eligible target</FieldTitle>
                  <InputGroup>
                    <InputGroupAddon><Search aria-hidden="true" /></InputGroupAddon>
                    <InputGroupInput
                      aria-label={`Search targets for ${item.definition.display_name}`}
                      onChange={(event) => setQuery(event.currentTarget.value)}
                      placeholder="Search exact model, service, voice, or connection"
                      value={query}
                    />
                  </InputGroup>
                </Field>
                <Field>
                  <FieldTitle>Provider target and connection</FieldTitle>
                  <Select
                    disabled={targets.isPending || candidates.length === 0}
                    onValueChange={setSelection}
                    value={selection || '__none__'}
                  >
                    <SelectTrigger className="w-full"><SelectValue placeholder="Select an eligible target" /></SelectTrigger>
                    <SelectContent>
                      <SelectItem disabled value="__none__">Select an eligible target</SelectItem>
                      {item.assignment && !candidates.some((candidate) => candidate.key === currentAssignmentKey) ? (
                        <SelectItem value={currentAssignmentKey}>Current · {technicalTargetLabel(item.assignment.target)}</SelectItem>
                      ) : null}
                      {visibleCandidates.map((candidate) => (
                        <SelectItem key={candidate.key} value={candidate.key}>{candidate.label}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p className="text-xs leading-5 text-muted-foreground">
                    The full {item.definition.capability.toUpperCase()} target catalog is considered. Only enabled, packaged, connected, and {item.definition.required_readiness.replaceAll('_', ' ')} candidates are selectable.
                  </p>
                </Field>

                {targets.isError ? (
                  <Alert variant="destructive"><AlertDescription>{errorMessage(targets.error)}</AlertDescription></Alert>
                ) : null}

                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="text-xs text-muted-foreground">
                    {item.resolution.reason_codes.length > 0
                      ? item.resolution.reason_codes.join(' · ')
                      : 'All current role requirements pass.'}
                  </div>
                  <div className="flex gap-2">
                    {item.assignment ? (
                      <Button
                        disabled={clear.isPending}
                        onClick={async () => {
                          try {
                            await clear.mutateAsync({
                              expectedVersion: item.assignment!.version,
                              roleId: item.definition.role_id,
                            })
                            notify.success(`${item.definition.display_name} cleared.`)
                          } catch (error) {
                            notify.error(errorMessage(error))
                          }
                        }}
                        type="button"
                        variant="ghost"
                      >
                        Clear
                      </Button>
                    ) : null}
                    <Button
                      disabled={!selectedCandidate || selection === currentAssignmentKey || assign.isPending}
                      onClick={() => void save()}
                      type="button"
                    >
                      {assign.isPending ? 'Saving…' : 'Save assignment'}
                    </Button>
                  </div>
                </div>
              </div>

              <div className="grid gap-3 text-sm md:grid-cols-2">
                <div>
                  <p className="text-[10px] font-semibold uppercase tracking-[0.1em] text-muted-foreground">Consumers</p>
                  <p className="mt-1 text-pretty">{item.definition.consumers.join(', ')}</p>
                </div>
                <div>
                  <p className="text-[10px] font-semibold uppercase tracking-[0.1em] text-muted-foreground">Behavior profile</p>
                  <p className="mt-1 font-mono text-xs">{item.definition.behavior_profile_id ?? 'No separate behavior profile'}</p>
                </div>
              </div>
            </TabsContent>
            <TabsContent className="pt-3" value="manifest">
              {item.assignment ? (
                <pre className="max-h-[34rem] overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted/45 p-4 text-xs leading-5">
                  {JSON.stringify(item.assignment.normalized_manifest, null, 2)}
                </pre>
              ) : (
                <Empty className="min-h-40 border border-border/60 p-4">
                  <EmptyMedia variant="icon"><Braces aria-hidden="true" /></EmptyMedia>
                  <EmptyHeader><EmptyTitle className="text-sm">No resolved manifest</EmptyTitle><EmptyDescription>Assign a ready target to publish a normalized manifest.</EmptyDescription></EmptyHeader>
                </Empty>
              )}
            </TabsContent>
          </Tabs>
        </div>
      </ScrollArea>
    </main>
  )
}

export function ServiceRolesSettings({ organizationPublicId }: { organizationPublicId: string }) {
  const roles = useServiceRoles(organizationPublicId)
  const [selectedRoleId, setSelectedRoleId] = useState<string | null>(null)
  const roleRows = roles.data?.items ?? []

  useEffect(() => {
    if (selectedRoleId && roleRows.some((role) => role.definition.role_id === selectedRoleId)) return
    setSelectedRoleId(roleRows[0]?.definition.role_id ?? null)
  }, [roleRows, selectedRoleId])

  const selectedRole = roleRows.find((role) => role.definition.role_id === selectedRoleId) ?? null
  const readyCount = roleRows.filter((role) => role.resolution.eligible).length

  return (
    <section className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden" data-testid="service-roles-settings">
      <AiConfigurationPageHeader
        description="Bind an exact enabled, verified provider target to each backend-defined PDO responsibility."
        title="Service Roles"
        trailing={(
          <>
          <Badge variant="outline">{roles.isPending ? '—' : roleRows.length} roles</Badge>
          <Badge variant="outline">{roles.isPending ? '—' : readyCount} ready</Badge>
          </>
        )}
      />

      {roles.isError ? (
        <Alert className="rounded-none border-x-0 border-t-0" variant="destructive">
          <ShieldX aria-hidden="true" />
          <AlertTitle>Could not load Service Roles</AlertTitle>
          <AlertDescription>{errorMessage(roles.error)}</AlertDescription>
        </Alert>
      ) : null}

      {roles.isPending ? (
        <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 p-4 lg:grid-cols-[18rem_minmax(0,1fr)]">
          <Skeleton className="h-full min-h-64" />
          <Skeleton className="h-full min-h-64" />
        </div>
      ) : (
        <div className="grid min-h-0 flex-1 grid-cols-1 grid-rows-[minmax(14rem,38vh)_minmax(0,1fr)] overflow-hidden lg:grid-cols-[18rem_minmax(0,1fr)] lg:grid-rows-1">
          <RoleNavigator onSelect={setSelectedRoleId} roles={roleRows} selectedRoleId={selectedRoleId} />
          <RoleDetail item={selectedRole} organizationPublicId={organizationPublicId} />
        </div>
      )}
    </section>
  )
}
