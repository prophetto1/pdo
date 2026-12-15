'use client'

import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { IconAt, IconUsers } from '@tabler/icons-react'

import { Button } from '@/components/ui/button'
import { cn } from '@/lib/cn'
import {
  getRoomAgentStatus,
  roomAgentStatusQueryKey,
  type RoomAgentScope,
  type RoomLiveAgent,
} from '@/lib/room-agents-api'
import { typographyStyle } from '@/lib/design-system'

/**
 * Above the composer: live agents with green lights; All / multi-select → @mentions.
 */
/**
 * DEFERRED — not wired into workbench. Sticky To: on RoomPeopleSidebar is the protocol.
 */
export function ComposerAgentPicker({
  className,
  onInsertMention,
  scope,
}: {
  className?: string
  onInsertMention?: (text: string) => void
  scope: RoomAgentScope
}) {
  const liveQuery = useQuery({
    queryKey: roomAgentStatusQueryKey(scope),
    queryFn: () => getRoomAgentStatus(scope),
    refetchOnWindowFocus: false,
    staleTime: Number.POSITIVE_INFINITY,
  })

  const live = liveQuery.data ?? []
  const [selected, setSelected] = useState<string[]>([])

  const selectedSet = useMemo(() => new Set(selected), [selected])

  const toggle = (name: string) => {
    setSelected((prev) =>
      prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name],
    )
  }

  const selectAll = () => {
    setSelected(live.map((a) => a.name))
  }

  const clear = () => setSelected([])

  const mentionSelected = () => {
    const names = selected.length > 0 ? selected : live.map((a) => a.name)
    if (names.length === 0) return
    onInsertMention?.(`${names.map((n) => `@${n}`).join(' ')} `)
  }

  const mentionOne = (agent: RoomLiveAgent) => {
    onInsertMention?.(`@${agent.name} `)
  }

  if (live.length === 0 && !liveQuery.isLoading) {
    return (
      <div
        className={cn(
          'flex items-center gap-2 rounded-xl border border-dashed border-border/70 bg-muted/20 px-3 py-2',
          className,
        )}
        data-testid="composer-agent-picker-empty"
      >
        <IconUsers className="size-3.5 text-muted-foreground" />
        <span className="text-muted-foreground" style={typographyStyle('ui.micro')}>
          No agents in the room yet — use <strong className="text-foreground">New agent</strong>.
        </span>
      </div>
    )
  }

  return (
    <div
      className={cn(
        'rounded-xl border border-border/70 bg-card/80 px-2.5 py-2 shadow-sm',
        className,
      )}
      data-testid="composer-agent-picker"
    >
      <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
        <span
          className="font-semibold uppercase tracking-[0.1em] text-muted-foreground"
          style={typographyStyle('ui.micro')}
        >
          In room
        </span>
        <Button
          className="h-7 px-2 text-xs"
          disabled={live.length === 0}
          onClick={selectAll}
          size="sm"
          type="button"
          variant="outline"
        >
          All
        </Button>
        {selected.length > 0 ? (
          <Button className="h-7 px-2 text-xs" onClick={clear} size="sm" type="button" variant="ghost">
            Clear
          </Button>
        ) : null}
        <Button
          className="ml-auto h-7 gap-1 px-2 text-xs"
          disabled={live.length === 0}
          onClick={mentionSelected}
          size="sm"
          type="button"
          variant="secondary"
        >
          <IconAt className="size-3.5" />
          Mention {selected.length > 0 ? selected.length : 'all'}
        </Button>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {live.map((agent) => {
          const on = selectedSet.has(agent.name)
          return (
            <button
              className={cn(
                'inline-flex h-8 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium transition-colors',
                on
                  ? 'border-primary bg-primary/10 text-foreground'
                  : 'border-border bg-background hover:bg-muted/50',
              )}
              key={agent.name}
              onClick={() => toggle(agent.name)}
              onDoubleClick={() => mentionOne(agent)}
              title={
                agent.label && agent.label !== agent.name
                  ? `${agent.label} — click select, double-click @mention`
                  : 'Click select, double-click @mention'
              }
              type="button"
            >
              <span
                className={cn(
                  'size-2 shrink-0 rounded-full',
                  agent.busy
                    ? 'bg-amber-400'
                    : agent.available
                      ? 'bg-emerald-500'
                      : 'bg-muted-foreground/50',
                )}
              />
              <span
                className="size-2 shrink-0 rounded-sm"
                style={{ backgroundColor: agent.color }}
                aria-hidden
              />
              @{agent.name}
              {agent.label && agent.label !== agent.name ? (
                <span className="max-w-[5rem] truncate text-muted-foreground">{agent.label}</span>
              ) : null}
            </button>
          )
        })}
      </div>
    </div>
  )
}
