'use client'

import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { IconAt } from '@tabler/icons-react'

import { MaterialSymbol } from '@/components/icons/MaterialSymbol'

import { Button } from '@/components/ui/button'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { cn } from '@/lib/cn'
import { getRoomAgentStatus, type RoomAgentScope, type RoomLiveAgent } from '@/lib/room-agents-api'
import { typographyStyle } from '@/lib/design-system'

/** Fixed Grok fleet seats for this PO cell (not Claude/Codex brand picker). */
export const GROK_SEAT_COUNT = 7

export function grokSeatName(index: number): string {
  return `grok-${index}`
}

/** Map live registry names onto seat ids (bare "grok" counts as grok-1). */
export function matchLiveToSeat(
  seat: string,
  live: RoomLiveAgent[],
): RoomLiveAgent | undefined {
  const exact = live.find((a) => a.name === seat)
  if (exact) return exact
  if (seat === 'grok-1') {
    return live.find((a) => a.name === 'grok')
  }
  return undefined
}

/**
 * One header button → modal of grok-1 … grok-N seats.
 * Address inserts @seat into the composer. No multi-brand Call strip.
 */
/**
 * DEFERRED — multi-CLI seats not product-default yet.
 * Prefer RoomPeopleSidebar; fold multi-seat here only when explicit Add seat ships.
 */
export function GrokSeatsModal({
  className,
  onInsertMention,
  scope,
  seatCount = GROK_SEAT_COUNT,
}: {
  className?: string
  onInsertMention?: (text: string) => void
  scope: RoomAgentScope
  seatCount?: number
}) {
  const [open, setOpen] = useState(false)

  const liveQuery = useQuery({
    queryKey: ['room-agent-status', scope.organizationPublicId, scope.projectPublicId, scope.sessionHash],
    queryFn: () => getRoomAgentStatus(scope),
    refetchInterval: open ? 2000 : 5000,
    staleTime: 800,
  })

  const live = liveQuery.data ?? []
  const seats = useMemo(
    () => Array.from({ length: seatCount }, (_, i) => grokSeatName(i + 1)),
    [seatCount],
  )

  const inRoomCount = seats.filter((seat) => matchLiveToSeat(seat, live)).length

  return (
    <Dialog onOpenChange={setOpen} open={open}>
      <IconTooltip label="Open Grok seats (grok-1 … grok-7)">
        <DialogTrigger asChild>
          <Button
            aria-label={`Grok seats, ${inRoomCount} of ${seatCount} in room`}
            className={cn(
              'h-8 gap-1.5 px-2.5 text-xs font-medium',
              inRoomCount > 0
                ? 'border border-emerald-500/40 bg-emerald-500/10 hover:bg-emerald-500/15'
                : undefined,
              className,
            )}
            size="sm"
            type="button"
            variant={inRoomCount > 0 ? 'outline' : 'secondary'}
          >
            <MaterialSymbol name="psychology" size="sm" />
            Grok seats
            <span
              className={cn(
                'rounded-full px-1.5 py-0.5 font-semibold',
                inRoomCount > 0
                  ? 'bg-emerald-500/20 text-emerald-800 dark:text-emerald-200'
                  : 'bg-muted text-muted-foreground',
              )}
              style={typographyStyle('ui.micro')}
            >
              {inRoomCount}/{seatCount}
            </span>
          </Button>
        </DialogTrigger>
      </IconTooltip>

      <DialogContent className="sm:max-w-md" data-testid="grok-seats-modal">
        <DialogHeader>
          <DialogTitle>Grok seats</DialogTitle>
          <DialogDescription>
            Fleet for this room: <code className="text-foreground">grok-1</code> through{' '}
            <code className="text-foreground">grok-{seatCount}</code>. Address puts{' '}
            <code className="text-foreground">@seat</code> in the message box — not a brand picker.
          </DialogDescription>
        </DialogHeader>

        <div className="max-h-[min(24rem,50vh)] space-y-1.5 overflow-y-auto pr-0.5">
          {seats.map((seat) => {
            const agent = matchLiveToSeat(seat, live)
            const liveHere = Boolean(agent)
            const busy = Boolean(agent?.busy)
            return (
              <div
                className={cn(
                  'flex items-center gap-2 rounded-lg border px-3 py-2',
                  liveHere
                    ? 'border-emerald-500/35 bg-emerald-500/[0.07]'
                    : 'border-border/70 bg-muted/20',
                )}
                key={seat}
              >
                <span
                  className={cn(
                    'size-2 shrink-0 rounded-full',
                    busy
                      ? 'bg-amber-400'
                      : liveHere
                        ? 'bg-emerald-500'
                        : 'bg-muted-foreground/40',
                  )}
                  title={busy ? 'busy' : liveHere ? 'in room' : 'not in room'}
                />
                <div className="min-w-0 flex-1">
                  <div className="font-semibold tracking-tight">@{seat}</div>
                  <div className="text-muted-foreground" style={typographyStyle('ui.micro')}>
                    {liveHere
                      ? busy
                        ? 'In room · busy'
                        : agent?.name && agent.name !== seat
                          ? `In room as ${agent.name}`
                          : 'In room'
                      : 'Empty seat'}
                  </div>
                </div>
                <Button
                  className="h-8 shrink-0 gap-1 px-2.5 text-xs"
                  disabled={!liveHere}
                  onClick={() => {
                    // Always address by seat id (grok-1…), even if registry used bare "grok".
                    onInsertMention?.(`@${seat} `)
                    setOpen(false)
                  }}
                  size="sm"
                  type="button"
                  variant={liveHere ? 'default' : 'ghost'}
                >
                  <IconAt className="size-3.5" />
                  Address
                </Button>
              </div>
            )
          })}
        </div>

        {liveQuery.isError ? (
          <p className="text-destructive" style={typographyStyle('ui.micro')}>
            Could not load room status.
          </p>
        ) : null}

        <p className="text-muted-foreground" style={typographyStyle('ui.micro')}>
          Seats light up when a Grok instance is registered on this board. Use stable names{' '}
          <code className="text-foreground">grok-1</code>… when joining so they map here.
        </p>
      </DialogContent>
    </Dialog>
  )
}
