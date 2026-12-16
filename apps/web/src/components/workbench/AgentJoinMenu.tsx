import { Fragment, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  IconAt,
  IconPlayerPlay,
  IconPlayerStop,
  IconUserPlus,
} from '@tabler/icons-react'

import { MaterialSymbol } from '@/components/icons/MaterialSymbol'

import { Button } from '@/components/ui/button'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { errorMessage } from '@/lib/pdo-api'
import { cn } from '@/lib/cn'
import { typographyStyle } from '@/lib/design-system'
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

const ACTIVE_RUNTIME_STATUSES = new Set([
  'resolving',
  'launching',
  'reconnecting',
  'online',
  'stopping',
  'stop_failed',
])

/** Insert `@a @b ` for all live available agents. */
export function formatMentionAll(agents: RoomLiveAgent[]): string {
  const names = agents.filter((agent) => agent.available).map((agent) => agent.name)
  if (names.length === 0) return ''
  return `${names.map((name) => `@${name}`).join(' ')} `
}

function liveInstances(actor: RepositoryActor, live: RoomLiveAgent[]): RoomLiveAgent[] {
  return live.filter(
    (instance) =>
      instance.name === actor.actor_id || instance.name.startsWith(`${actor.actor_id}-`),
  )
}

function activeRuntime(
  actor: RepositoryActor,
  sessions: RoomInvocationSession[],
): RoomInvocationSession | undefined {
  return sessions.find(
    (session) =>
      session.actor_id === actor.actor_id && ACTIVE_RUNTIME_STATUSES.has(session.status),
  )
}

export function canManageAgentsInChat(
  chat: { chatHash: string; isMain: boolean } | undefined,
  requestedChatHash: string | null,
  switching: boolean,
): boolean {
  return !switching && !!chat?.isMain && !!chat.chatHash && chat.chatHash === requestedChatHash
}

/**
 * Start / address agents for the current room (member list companion).
 * Harness and model are chosen when starting someone.
 */
export function AgentJoinMenu({
  chatHash,
  className,
  compact = false,
  onInsertMention,
  sessionHash,
  organizationPublicId,
  projectPublicId,
}: {
  chatHash: string
  className?: string
  compact?: boolean
  onInsertMention?: (text: string) => void
  sessionHash?: string
  organizationPublicId?: string
  projectPublicId?: string
}) {
  const [open, setOpen] = useState(false)
  const [statusLine, setStatusLine] = useState<string | null>(null)
  const queryClient = useQueryClient()
  const scope = { organizationPublicId, projectPublicId, sessionHash }
  const scoped = Boolean(organizationPublicId && projectPublicId && sessionHash && chatHash)
  const optionsKey = roomInvocationOptionsQueryKey({ ...scope, chatHash })
  const roomOptionsKey = roomInvocationOptionsQueryKey(scope)
  const statusKey = roomAgentStatusQueryKey(scope)

  const optionsQuery = useQuery({
    queryKey: optionsKey,
    queryFn: () =>
      getRoomInvocationOptions({
        organizationPublicId: organizationPublicId!,
        projectPublicId: projectPublicId!,
        sessionHash: sessionHash!,
        chatHash,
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

  const actors = optionsQuery.data?.actors ?? []
  const runtimeSessions = optionsQuery.data?.runtime_sessions ?? []
  const live = liveQuery.data ?? []
  const liveCount = live.filter((agent) => agent.available && agent.kind !== 'ack').length
  const activeCount = runtimeSessions.filter((runtime) =>
    ACTIVE_RUNTIME_STATUSES.has(runtime.status),
  ).length

  const summary = useMemo(() => {
    if ((optionsQuery.isLoading || liveQuery.isLoading) && actors.length === 0) return '…'
    if (actors.length === 0) return '0 agents'
    return `${actors.length} agents · ${activeCount} active`
  }, [activeCount, actors.length, liveQuery.isLoading, optionsQuery.isLoading])

  const launchMutation = useMutation({
    mutationFn: ({
      actor,
      harness,
      model,
    }: {
      actor: RepositoryActor
      harness: RepositoryActorHarness
      model: RepositoryActorModel
    }) => {
      if (!organizationPublicId || !projectPublicId || !sessionHash || !chatHash) {
        throw new Error('Open a repository room before starting an actor.')
      }
      return createRoomInvocation({
        actorId: actor.actor_id,
        harnessProfileId: harness.harness_profile_id,
        modelProfileId: model.model_profile_id,
        organizationPublicId,
        projectPublicId,
        sessionHash,
        chatHash,
      })
    },
    onMutate: ({ actor, harness, model }) => {
      setStatusLine(`Starting ${actor.label} with ${harness.label} · ${model.label}…`)
    },
    onSuccess: async (result) => {
      setStatusLine(`Launching @${result.actor_id} with ${result.harness_profile_id}.`)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: roomOptionsKey }),
        queryClient.invalidateQueries({ queryKey: statusKey, exact: true }),
      ])
    },
    onError: (error) => setStatusLine(errorMessage(error)),
  })

  const stopMutation = useMutation({
    mutationFn: (runtimeSessionId: string) => {
      if (!organizationPublicId || !projectPublicId || !sessionHash || !chatHash) {
        throw new Error('Open a repository room before stopping an actor.')
      }
      return stopRoomInvocation({
        runtimeSessionId,
        organizationPublicId,
        projectPublicId,
        sessionHash,
        chatHash,
      })
    },
    onMutate: () => setStatusLine('Stopping governed runtime…'),
    onSuccess: async (result) => {
      setStatusLine(`Stopped @${result.actor_id}.`)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: roomOptionsKey }),
        queryClient.invalidateQueries({ queryKey: statusKey, exact: true }),
      ])
    },
    onError: (error) => setStatusLine(errorMessage(error)),
  })

  const mentionOne = (agent: RoomLiveAgent) => {
    onInsertMention?.(`@${agent.name} `)
    setOpen(false)
  }
  const mentionAll = () => {
    const text = formatMentionAll(live)
    if (text) {
      onInsertMention?.(text)
      setOpen(false)
    }
  }

  const working = actors.flatMap((actor) => {
    const runtime = activeRuntime(actor, runtimeSessions)
    return runtime?.status === 'online' && liveInstances(actor, live).some((instance) => instance.busy)
      ? [{ runtime, actor }]
      : []
  })
  const workingAgent = compact && working.length === 1 ? working[0] : undefined

  return (
    <>
    <DropdownMenu onOpenChange={setOpen} open={open}>
      <IconTooltip label="Agents — call, address, or stop">
        <DropdownMenuTrigger asChild>
          <Button
            aria-label={`Agents, ${summary}, ${liveCount} live. Open to call, address, or stop an agent.`}
            className={cn(
              compact ? 'size-7 shrink-0' : 'h-8 gap-1.5 px-2.5 text-xs font-medium',
              liveCount > 0
                ? 'border border-emerald-500/40 bg-emerald-500/10 text-foreground hover:bg-emerald-500/15'
                : undefined,
              className,
            )}
            size={compact ? 'icon-sm' : 'sm'}
            variant={liveCount > 0 ? 'outline' : 'ghost'}
          >
            <MaterialSymbol name="psychology" size="sm" />
            {!compact && <>Agents
            <span
              className={cn(
                'rounded-full px-1.5 py-0.5 font-medium',
                liveCount > 0
                  ? 'bg-emerald-500/20 text-emerald-700 dark:text-emerald-300'
                  : 'bg-muted text-muted-foreground',
              )}
              style={typographyStyle('ui.micro')}
            >
              {summary}
            </span></>}
          </Button>
        </DropdownMenuTrigger>
      </IconTooltip>
      <DropdownMenuContent align="end" className="w-80">
        <DropdownMenuGroup>
          <DropdownMenuLabel className="text-xs font-semibold">
            {optionsQuery.data?.repository.name ?? 'Agents'}
          </DropdownMenuLabel>
          <div className="px-2 pb-1.5 text-[11px] leading-snug text-muted-foreground">
            Choose an agent to call into this room, address, or stop.
          </div>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        {!scoped ? (
          <DropdownMenuItem disabled>Open a repository room first</DropdownMenuItem>
        ) : optionsQuery.isLoading ? (
          <DropdownMenuItem disabled>Loading project agents…</DropdownMenuItem>
        ) : optionsQuery.isError ? (
          <div className="px-2 py-2 text-xs leading-relaxed text-muted-foreground">
            {errorMessage(optionsQuery.error)}
          </div>
        ) : actors.length === 0 ? (
          <DropdownMenuItem disabled>No agents in this project</DropdownMenuItem>
        ) : (
          actors.map((actor) => {
            const instances = liveInstances(actor, live)
            const online = instances.find(
              (instance) => instance.available && instance.kind !== 'ack',
            )
            const runtime = activeRuntime(actor, runtimeSessions)
            return (
              <DropdownMenuSub key={actor.actor_id}>
                <DropdownMenuSubTrigger
                  aria-label={`Agent ${actor.label}`}
                  className="gap-2"
                >
                  <span
                    aria-hidden
                    className={cn(
                      'size-2 shrink-0 rounded-full',
                      online ? 'bg-emerald-400' : runtime ? 'bg-amber-400' : 'bg-muted-foreground/40',
                    )}
                  />
                  <span className="min-w-0 flex-1 truncate">
                    <span className="font-medium">{actor.label}</span>
                    <span className="ml-1 text-muted-foreground">@{actor.actor_id}</span>
                  </span>
                  <span className="text-[10px] text-muted-foreground">
                    {runtime?.status ?? actor.role}
                  </span>
                </DropdownMenuSubTrigger>
                <DropdownMenuSubContent className="w-72">
                  {online ? (
                    <>
                      <DropdownMenuItem onSelect={() => mentionOne(online)}>
                        <IconAt className="mr-2 size-3.5" />
                        Mention @{online.name}
                      </DropdownMenuItem>
                      <DropdownMenuSeparator />
                    </>
                  ) : null}
                  {runtime ? (
                    <>
                      <DropdownMenuGroup>
                        <DropdownMenuLabel className="text-[11px]">
                          {runtime.harness_profile_id} · {runtime.status}
                        </DropdownMenuLabel>
                        <DropdownMenuItem
                          aria-label={`Stop ${actor.label}`}
                          disabled={
                            stopMutation.isPending ||
                            runtime.status === 'resolving' ||
                            runtime.status === 'stopping'
                          }
                          onSelect={(event) => {
                            event.preventDefault()
                            stopMutation.mutate(runtime.runtime_session_id)
                          }}
                        >
                          <IconPlayerStop className="mr-2 size-3.5" />
                          Stop {actor.label}
                        </DropdownMenuItem>
                      </DropdownMenuGroup>
                      <DropdownMenuSeparator />
                    </>
                  ) : null}
                  <DropdownMenuGroup>
                    <DropdownMenuLabel className="text-[11px]">Call into room with</DropdownMenuLabel>
                    {actor.harnesses.map((harness) => (
                      <Fragment key={harness.harness_profile_id}>
                        {harness.available && harness.models.length > 0 ? (
                          harness.models.map((model) => (
                            <DropdownMenuItem
                              aria-label={`Call ${actor.label} with ${harness.label} · ${model.label}`}
                              disabled={Boolean(runtime) || launchMutation.isPending}
                              key={`${harness.harness_profile_id}:${model.model_profile_id ?? 'default'}`}
                              onSelect={(event) => {
                                event.preventDefault()
                                launchMutation.mutate({ actor, harness, model })
                              }}
                            >
                              <IconPlayerPlay className="mr-2 size-3.5" />
                              {harness.label} · {model.label}
                            </DropdownMenuItem>
                          ))
                        ) : (
                          <DropdownMenuItem disabled>
                            {harness.label} — unavailable
                          </DropdownMenuItem>
                        )}
                        {!harness.available && harness.blocked_reason ? (
                          <div className="px-2 pb-1 text-[10px] leading-snug text-muted-foreground">
                            {harness.blocked_reason}
                          </div>
                        ) : null}
                      </Fragment>
                    ))}
                  </DropdownMenuGroup>
                </DropdownMenuSubContent>
              </DropdownMenuSub>
            )
          })
        )}
        {statusLine ? (
          <>
            <DropdownMenuSeparator />
            <div className="px-2 py-1.5 text-[11px] leading-snug text-muted-foreground">
              {statusLine}
            </div>
          </>
        ) : null}
        {onInsertMention && liveCount > 1 ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={mentionAll}>
              <IconUserPlus className="mr-2 size-3.5" />
              Mention all live
            </DropdownMenuItem>
          </>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
    {workingAgent && (
      <Button
        aria-label={`Stop ${workingAgent.actor.label}`}
        className="h-7 shrink-0 gap-1 px-2 text-xs"
        disabled={stopMutation.isPending}
        onClick={() => stopMutation.mutate(workingAgent.runtime.runtime_session_id)}
        size="sm"
        type="button"
        variant="outline"
      >
        <span aria-hidden="true" className="size-2.5 rounded-full border border-current border-r-transparent motion-safe:animate-spin" />
        Stop <span className="pdo-thread-stop-label max-w-16 truncate">{workingAgent.actor.label}</span>
      </Button>
    )}
    {compact && statusLine && <span role="status" className="sr-only">{statusLine}</span>}
    </>
  )
}

