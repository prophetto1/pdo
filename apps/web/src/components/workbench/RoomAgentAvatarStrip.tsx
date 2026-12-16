'use client'

/**
 * Compact room-agent avatar stack for the chat session chrome row (right end).
 * Roster source: project actors + live seat status (same APIs as Call / presence).
 */

import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'

import { Avatar, AvatarBadge, AvatarFallback, AvatarGroup } from '@/components/ui/avatar'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import { cn } from '@/lib/cn'
import {
  getRoomAgentStatus,
  getRoomInvocationOptions,
  roomAgentStatusQueryKey,
  roomInvocationOptionsQueryKey,
  type RepositoryActor,
  type RoomLiveAgent,
} from '@/lib/room-agents-api'

type RoomAgentAvatarStripProps = {
  chatHash: string
  className?: string
  visibleLimit?: number
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
}

type StripAgent = {
  key: string
  label: string
  color: string
  online: boolean
  busy: boolean
}

function initials(label: string): string {
  const parts = label.trim().split(/\s+/).filter(Boolean)
  if (parts.length >= 2) {
    return `${parts[0]![0] ?? ''}${parts[1]![0] ?? ''}`.toUpperCase()
  }
  return label.slice(0, 2).toUpperCase() || '?'
}

function actorInstances(actor: RepositoryActor, live: RoomLiveAgent[]): RoomLiveAgent[] {
  return live.filter(
    (instance) =>
      instance.name === actor.actor_id || instance.name.startsWith(`${actor.actor_id}-`),
  )
}

function roleColor(role: string): string {
  if (role === 'principal') return '#b45309'
  if (role === 'manager') return '#7c3aed'
  if (role === 'worker') return '#2563eb'
  return '#64748b'
}

function mergeStripAgents(actors: RepositoryActor[], live: RoomLiveAgent[]): StripAgent[] {
  const matched = new Set<string>()
  const rows: StripAgent[] = actors.map((actor) => {
    const instances = actorInstances(actor, live)
    for (const instance of instances) matched.add(instance.name)
    const instance =
      instances.find((candidate) => candidate.available && candidate.kind !== 'ack')
      ?? instances[0]
    const isSmoke = instance?.kind === 'ack'
    return {
      key: actor.actor_id,
      label: actor.label || actor.actor_id,
      color: instance?.color ?? roleColor(actor.role),
      online: Boolean(instance?.available) && !isSmoke,
      busy: Boolean(instance?.busy),
    }
  })

  for (const instance of live) {
    if (matched.has(instance.name) || instance.kind === 'ack') continue
    rows.push({
      key: `live:${instance.name}`,
      label: instance.label || instance.name,
      color: instance.color || '#888888',
      online: Boolean(instance.available),
      busy: instance.busy,
    })
  }

  return rows
}

const MAX_VISIBLE = 5

export function RoomAgentAvatarStrip({
  chatHash,
  className,
  organizationPublicId,
  projectPublicId,
  sessionHash,
  visibleLimit = MAX_VISIBLE,
}: RoomAgentAvatarStripProps) {
  const scope = { organizationPublicId, projectPublicId, sessionHash }
  const scoped = Boolean(organizationPublicId && projectPublicId && sessionHash && chatHash)

  const optionsQuery = useQuery({
    queryKey: roomInvocationOptionsQueryKey({ ...scope, chatHash }),
    queryFn: () =>
      getRoomInvocationOptions({
        organizationPublicId,
        projectPublicId,
        sessionHash,
        chatHash,
      }),
    enabled: scoped,
    refetchOnWindowFocus: false,
    staleTime: Number.POSITIVE_INFINITY,
  })

  const liveQuery = useQuery({
    queryKey: roomAgentStatusQueryKey(scope),
    queryFn: () => getRoomAgentStatus(scope),
    enabled: scoped,
    refetchOnWindowFocus: false,
    staleTime: Number.POSITIVE_INFINITY,
  })

  const agents = useMemo(() => {
    const actors = optionsQuery.data?.actors ?? []
    const live = liveQuery.data ?? []
    return mergeStripAgents(actors, live)
  }, [liveQuery.data, optionsQuery.data?.actors])

  if (!scoped || agents.length === 0) {
    return (
      <div
        aria-hidden={agents.length === 0}
        className={cn('flex min-h-6 shrink-0 items-center justify-end', className)}
        data-testid="chat-session-agent-avatars"
      />
    )
  }

  const visible = agents.slice(0, visibleLimit)
  const overflow = agents.length - visible.length

  return (
    <div
      aria-label="Room agents"
      className={cn('flex min-h-6 shrink-0 items-center justify-end', className)}
      data-testid="chat-session-agent-avatars"
      role="group"
    >
      <AvatarGroup className="-space-x-1.5">
        {visible.map((agent) => (
          <IconTooltip key={agent.key} label={agent.label}>
            <Avatar size="sm">
              <AvatarFallback
                className="text-[9px] font-medium text-white"
                style={{ backgroundColor: agent.color }}
              >
                {initials(agent.label)}
              </AvatarFallback>
              <AvatarBadge
                className={cn(
                  agent.online
                    ? agent.busy
                      ? 'bg-amber-400'
                      : 'bg-emerald-500'
                    : 'bg-muted-foreground/50',
                )}
              />
            </Avatar>
          </IconTooltip>
        ))}
        {overflow > 0 ? (
          <Avatar size="sm">
            <AvatarFallback className="text-[9px] font-medium">+{overflow}</AvatarFallback>
          </Avatar>
        ) : null}
      </AvatarGroup>
    </div>
  )
}
