'use client'

/** Room-scoped agent roster shown as the members-style Agents chat tab. */
import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { IconPhoneCall, IconPin, IconPinFilled, IconPlayerStop } from '@tabler/icons-react'

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Avatar, AvatarBadge, AvatarFallback } from '@/components/ui/avatar'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from '@/components/ui/empty'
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
import { cn } from '@/lib/cn'
import { typographyStyle } from '@/lib/design-system'
import { errorMessage } from '@/lib/pdo-api'
import {
  createRoomInvocation,
  getRoomAgentStatus,
  getRoomInvocationOptions,
  roomAgentStatusQueryKey,
  roomInvocationOptionsQueryKey,
  stopRoomInvocation,
  type RepositoryActor,
  type RepositoryActorHarness,
  type RepositoryActorModel,
  type RoomInvocationSession,
  type RoomLiveAgent,
} from '@/lib/room-agents-api'

type RoomAgentRow = {
  key: string
  actorId: string | null
  name: string
  label: string
  color: string
  online: boolean
  busy: boolean
  role: string
  actor: RepositoryActor | null
}

const ACTIVE_RUNTIME = new Set([
  'resolving',
  'launching',
  'reconnecting',
  'online',
  'stopping',
  'stop_failed',
])

const STOPPABLE_RUNTIME = new Set<RoomInvocationSession['status']>([
  'launching',
  'online',
  'reconnecting',
  'stop_failed',
])

function actorInstances(actor: RepositoryActor, live: RoomLiveAgent[]): RoomLiveAgent[] {
  return live.filter(
    (instance) =>
      instance.name === actor.actor_id || instance.name.startsWith(`${actor.actor_id}-`),
  )
}

function actorColor(role: string): string {
  if (role === 'principal') return '#b45309'
  if (role === 'manager') return '#7c3aed'
  if (role === 'worker') return '#2563eb'
  return '#64748b'
}

function initials(label: string): string {
  const parts = label.trim().split(/\s+/).filter(Boolean)
  if (parts.length >= 2) {
    return `${parts[0]![0] ?? ''}${parts[1]![0] ?? ''}`.toUpperCase()
  }
  return label.slice(0, 2).toUpperCase() || '?'
}

function defaultLaunchChoice(actor: RepositoryActor): {
  harness: RepositoryActorHarness
  model: RepositoryActorModel
} | null {
  for (const harness of actor.harnesses) {
    if (!harness.available || harness.models.length === 0) continue
    const model = harness.models.find((entry) => entry.default) ?? harness.models[0]
    if (model) return { harness, model }
  }
  return null
}

function mergeRoomAgents(actors: RepositoryActor[], live: RoomLiveAgent[]): RoomAgentRow[] {
  const matched = new Set<string>()
  const rows: RoomAgentRow[] = actors.map((actor) => {
    const instances = actorInstances(actor, live)
    for (const instance of instances) matched.add(instance.name)
    const instance =
      instances.find((candidate) => candidate.available && candidate.kind !== 'ack') ??
      instances[0]
    const isSmoke = instance?.kind === 'ack'
    return {
      key: actor.actor_id,
      actorId: actor.actor_id,
      name: instance?.name ?? actor.actor_id,
      label: actor.label,
      color: instance?.color ?? actorColor(actor.role),
      online: Boolean(instance?.available) && !isSmoke,
      busy: Boolean(instance?.busy),
      role: actor.role,
      actor,
    }
  })

  for (const instance of live) {
    if (matched.has(instance.name) || instance.kind === 'ack') continue
    rows.push({
      key: `live:${instance.name}`,
      actorId: null,
      name: instance.name,
      label: instance.label || instance.name,
      color: instance.color || '#888888',
      online: Boolean(instance.available),
      busy: instance.busy,
      role: instance.role || 'runtime',
      actor: null,
    })
  }

  rows.sort((left, right) => {
    if (left.online !== right.online) return left.online ? -1 : 1
    return left.label.localeCompare(right.label)
  })
  return rows
}

export function RoomAgentsPanel({
  className,
  onStickyTargetsChange,
  organizationPublicId,
  projectPublicId,
  sessionHash,
  stickyTargets = [],
}: {
  className?: string
  onStickyTargetsChange?: (names: string[]) => void
  organizationPublicId?: string
  projectPublicId?: string
  sessionHash?: string
  stickyTargets?: string[]
}) {
  const queryClient = useQueryClient()
  const [statusLine, setStatusLine] = useState<string | null>(null)
  const [callTarget, setCallTarget] = useState<RoomAgentRow | null>(null)
  const scope = { organizationPublicId, projectPublicId, sessionHash }
  const catalogKey = roomInvocationOptionsQueryKey(scope)
  const statusKey = roomAgentStatusQueryKey(scope)
  const scoped = Boolean(organizationPublicId && projectPublicId && sessionHash)

  const actorsQuery = useQuery({
    queryKey: catalogKey,
    queryFn: () =>
      getRoomInvocationOptions({
        organizationPublicId: organizationPublicId!,
        projectPublicId: projectPublicId!,
        sessionHash: sessionHash!,
      }),
    enabled: scoped,
    refetchOnWindowFocus: false,
    staleTime: Number.POSITIVE_INFINITY,
  })
  const liveQuery = useQuery({
    queryKey: statusKey,
    queryFn: () => getRoomAgentStatus(scope),
    enabled: scoped,
    refetchOnWindowFocus: false,
    staleTime: Number.POSITIVE_INFINITY,
  })

  const people = useMemo(
    () => mergeRoomAgents(actorsQuery.data?.actors ?? [], liveQuery.data ?? []),
    [actorsQuery.data?.actors, liveQuery.data],
  )
  const onlineNames = useMemo(
    () => new Set(people.filter((person) => person.online).map((person) => person.name)),
    [people],
  )
  const runtimeByActor = useMemo(() => {
    const map = new Map<string, RoomInvocationSession>()
    for (const runtimeSession of actorsQuery.data?.runtime_sessions ?? []) {
      if (ACTIVE_RUNTIME.has(runtimeSession.status)) {
        map.set(runtimeSession.actor_id, runtimeSession)
      }
    }
    return map
  }, [actorsQuery.data?.runtime_sessions])

  const setStickyTargets = (next: string[]) => {
    onStickyTargetsChange?.([...new Set(next)])
  }
  const toggleSticky = (name: string) => {
    if (stickyTargets.includes(name)) {
      setStickyTargets(stickyTargets.filter((candidate) => candidate !== name))
      setStatusLine(`Unpinned @${name}`)
      return
    }
    setStickyTargets([...stickyTargets, name])
    setStatusLine(`Pinned @${name} on To:`)
  }

  const callMutation = useMutation({
    mutationFn: async (actor: RepositoryActor) => {
      if (!organizationPublicId || !projectPublicId || !sessionHash) {
        throw new Error('Open a project room before calling an agent.')
      }
      const choice = defaultLaunchChoice(actor)
      if (!choice) throw new Error(`No available harness for ${actor.label}.`)
      return createRoomInvocation({
        actorId: actor.actor_id,
        harnessProfileId: choice.harness.harness_profile_id,
        modelProfileId: choice.model.model_profile_id,
        organizationPublicId,
        projectPublicId,
        sessionHash,
      })
    },
    onMutate: (actor) => {
      setStatusLine(`Calling ${actor.label} into this room...`)
    },
    onSuccess: async (result) => {
      setCallTarget(null)
      setStatusLine(`${result.actor_id} is entering the room...`)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: catalogKey, exact: true }),
        queryClient.invalidateQueries({ queryKey: statusKey, exact: true }),
      ])
    },
    onError: (error) => {
      setStatusLine(errorMessage(error))
    },
  })

  const stopMutation = useMutation({
    mutationFn: async (runtimeSession: RoomInvocationSession) => {
      if (!organizationPublicId || !projectPublicId || !sessionHash) {
        throw new Error('Open a project room before stopping an agent.')
      }
      return stopRoomInvocation({
        runtimeSessionId: runtimeSession.runtime_session_id,
        organizationPublicId,
        projectPublicId,
        sessionHash,
      })
    },
    onMutate: (runtimeSession) => {
      setStatusLine(`Stopping @${runtimeSession.actor_id}...`)
    },
    onSuccess: async (result) => {
      setStatusLine(`Stopped @${result.actor_id}.`)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: catalogKey, exact: true }),
        queryClient.invalidateQueries({ queryKey: statusKey, exact: true }),
      ])
    },
    onError: (error) => {
      setStatusLine(errorMessage(error))
    },
  })

  const requestCall = (person: RoomAgentRow) => {
    if (person.online) {
      toggleSticky(person.name)
      return
    }
    if (!person.actor || !defaultLaunchChoice(person.actor)) {
      setStatusLine(`Cannot call ${person.label}: no harness is available.`)
      return
    }
    if (person.actorId && runtimeByActor.has(person.actorId)) {
      setStatusLine(`${person.label} is already starting...`)
      return
    }
    setCallTarget(person)
  }

  const callChoice = callTarget?.actor ? defaultLaunchChoice(callTarget.actor) : null

  return (
    <div
      aria-label="Room agents"
      className={cn(
        'flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background',
        className,
      )}
      data-testid="room-agents-panel"
      role="region"
      style={typographyStyle('ui.body')}
    >
      {stickyTargets.length > 0 ? (
        <div className="flex flex-wrap items-center gap-1 border-b border-border px-2 py-1.5">
          <span className="text-muted-foreground" style={typographyStyle('ui.caption')}>
            To:
          </span>
          {stickyTargets.map((name) => (
            <IconTooltip key={name} label="Click to unpin">
              <Badge
                className="h-6 cursor-pointer gap-1 px-1.5 font-normal"
                onClick={() => toggleSticky(name)}
                style={typographyStyle('ui.caption')}
                variant={onlineNames.has(name) ? 'secondary' : 'outline'}
              >
                @{name}
                {!onlineNames.has(name) ? ' - off' : ''}
              </Badge>
            </IconTooltip>
          ))}
          <Button
            className="h-6 px-1.5"
            onClick={() => setStickyTargets([])}
            size="sm"
            style={typographyStyle('ui.caption')}
            type="button"
            variant="ghost"
          >
            Clear
          </Button>
        </div>
      ) : null}

      <ScrollArea className="min-h-0 w-full min-w-0 flex-1">
        <div className="min-w-0 max-w-full overflow-hidden p-1">
          {!scoped ? (
            <Empty className="border-0 py-6">
              <EmptyHeader>
                <EmptyTitle style={typographyStyle('ui.label')}>No room selected</EmptyTitle>
                <EmptyDescription style={typographyStyle('ui.caption')}>
                  Open a project conversation to see its agents.
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : actorsQuery.isError || liveQuery.isError ? (
            <Empty className="border-0 py-6">
              <EmptyHeader>
                <EmptyTitle style={typographyStyle('ui.label')}>
                  Could not load room agents
                </EmptyTitle>
                <EmptyDescription style={typographyStyle('ui.caption')}>
                  {errorMessage(actorsQuery.error ?? liveQuery.error)}
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (actorsQuery.isLoading || liveQuery.isLoading) && people.length === 0 ? (
            <p className="px-2 py-3 text-muted-foreground" style={typographyStyle('ui.caption')}>
              Loading agents...
            </p>
          ) : people.length === 0 ? (
            <Empty className="border-0 py-6">
              <EmptyHeader>
                <EmptyTitle style={typographyStyle('ui.label')}>No agents in this room</EmptyTitle>
                <EmptyDescription style={typographyStyle('ui.caption')}>
                  Agents that join this conversation will appear here.
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (
            <ItemGroup className="min-w-0 max-w-full gap-0" data-testid="room-agent-list">
              {people.map((person) => {
                const isPinned = stickyTargets.includes(person.name)
                const runtime =
                  person.actorId != null ? runtimeByActor.get(person.actorId) : undefined
                const starting = runtime?.status
                const canCall =
                  Boolean(person.actor) &&
                  !person.online &&
                  Boolean(defaultLaunchChoice(person.actor!))
                const statusLabel = person.online
                  ? person.busy
                    ? 'Busy'
                    : 'Live'
                  : starting
                    ? 'Entering...'
                    : 'Offline'

                return (
                  <Item
                    className={cn(
                      'h-[54px] w-full min-w-0 max-w-full cursor-default overflow-hidden border-transparent',
                      isPinned && 'selected bg-muted',
                    )}
                    key={person.key}
                    onDoubleClick={() => requestCall(person)}
                    size="sm"
                    variant="default"
                  >
                    <ItemMedia className="translate-y-0 self-center" variant="default">
                      <Avatar size="sm">
                        <AvatarFallback
                          className="text-white"
                          style={{
                            backgroundColor: person.color,
                            ...typographyStyle('ui.caption'),
                          }}
                        >
                          {initials(person.label)}
                        </AvatarFallback>
                        <IconTooltip label={statusLabel}>
                          <AvatarBadge
                            className={cn(
                              person.online && !person.busy && 'bg-emerald-500',
                              person.online && person.busy && 'bg-amber-400',
                              !person.online && starting && 'bg-amber-400',
                              !person.online && !starting && 'bg-muted-foreground/50',
                            )}
                          />
                        </IconTooltip>
                      </Avatar>
                    </ItemMedia>
                    <ItemContent className="min-w-0 max-w-full gap-0 overflow-hidden">
                      <ItemTitle
                        className="flex w-full min-w-0 max-w-full items-center gap-1 overflow-hidden whitespace-nowrap"
                        style={typographyStyle('ui.label')}
                      >
                        <span className="min-w-0 flex-1 truncate">{person.label}</span>
                        {isPinned ? (
                          <IconPinFilled
                            aria-label="pinned"
                            className="size-3.5 shrink-0 text-muted-foreground"
                          />
                        ) : null}
                      </ItemTitle>
                      <ItemDescription
                        className="w-full max-w-full overflow-hidden truncate whitespace-nowrap"
                        style={typographyStyle('ui.caption')}
                      >
                        {statusLabel} - {person.role}
                      </ItemDescription>
                    </ItemContent>
                    <ItemActions className="shrink-0">
                      {person.online ? (
                        <Button
                          aria-label={isPinned ? `Unpin ${person.label}` : `Pin ${person.label}`}
                          className="h-7 gap-1 px-2"
                          onClick={() => toggleSticky(person.name)}
                          size="sm"
                          style={typographyStyle('ui.caption')}
                          type="button"
                          variant={isPinned ? 'secondary' : 'outline'}
                        >
                          {isPinned ? (
                            <IconPinFilled className="size-3.5" />
                          ) : (
                            <IconPin className="size-3.5" />
                          )}
                          Pin
                        </Button>
                      ) : null}
                      {runtime ? (
                        <Button
                          aria-label={`Stop ${person.label}`}
                          className="h-7 gap-1 px-2"
                          disabled={
                            stopMutation.isPending || !STOPPABLE_RUNTIME.has(runtime.status)
                          }
                          onClick={() => stopMutation.mutate(runtime)}
                          size="sm"
                          style={typographyStyle('ui.caption')}
                          type="button"
                          variant="outline"
                        >
                          <IconPlayerStop className="size-3.5" />
                          Stop
                        </Button>
                      ) : !person.online ? (
                        <Button
                          aria-label={`Call ${person.label}`}
                          className="h-7 gap-1 px-2"
                          disabled={!canCall || callMutation.isPending}
                          onClick={() => requestCall(person)}
                          size="sm"
                          style={typographyStyle('ui.caption')}
                          type="button"
                          variant="default"
                        >
                          <IconPhoneCall className="size-3.5" />
                          Call
                        </Button>
                      ) : null}
                    </ItemActions>
                  </Item>
                )
              })}
            </ItemGroup>
          )}
        </div>
      </ScrollArea>

      {statusLine ? (
        <div
          className="shrink-0 border-t border-border px-2 py-1.5 leading-snug text-muted-foreground"
          role="status"
          style={typographyStyle('ui.caption')}
        >
          {statusLine}
        </div>
      ) : null}

      <AlertDialog
        onOpenChange={(open) => {
          if (!open && !callMutation.isPending) setCallTarget(null)
        }}
        open={Boolean(callTarget)}
      >
        <AlertDialogContent size="default">
          <AlertDialogHeader>
            <AlertDialogTitle>
              Call {callTarget?.label ?? 'agent'} into this room?
            </AlertDialogTitle>
            <AlertDialogDescription>
              {callChoice
                ? `Starts ${callTarget?.label} with ${callChoice.harness.label} - ${callChoice.model.label}.`
                : 'This agent will join the room as a live participant.'}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={callMutation.isPending}>Cancel</AlertDialogCancel>
            <AlertDialogAction
              disabled={callMutation.isPending}
              onClick={(event) => {
                event.preventDefault()
                if (callTarget?.actor) callMutation.mutate(callTarget.actor)
              }}
            >
              {callMutation.isPending ? 'Calling...' : 'Call into room'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}
