// MarketCard and MarketGallery adapted from OpenAgents agent-setup-market.tsx.
import { IconArrowRight, IconCpu, IconSearch, IconTerminal2 } from '@tabler/icons-react'
import { Fragment, useState, type ReactNode } from 'react'
import { Card, CardDescription, CardFooter, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import type { SetupPreset } from '@/lib/agent-capabilities-api'
import { cn } from '@/lib/cn'
import { MarketStatusBadge } from './AgentPresetStatus'

function MarketCard({ entry, selected, ready, onPick }: {
  entry: SetupPreset
  selected: boolean
  ready: boolean
  onPick: (entry: SetupPreset) => void
}) {
  const pending = entry.state === 'support_pending'
  const Icon = entry.id === 'glm' ? IconCpu : IconTerminal2
  return (
    <button
      aria-controls={selected ? 'agent-preset-setup-panel' : undefined}
      aria-pressed={selected}
      className="group min-w-0 rounded-xl text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
      disabled={pending}
      onClick={() => onPick(entry)}
      type="button"
    >
      <Card className={cn(
        'h-full gap-3 py-4 transition-colors',
        !pending && 'group-hover:bg-muted/50',
        selected && 'border-ring bg-muted/40',
      )}>
        <CardHeader className="flex items-start gap-3 px-4">
          <div className="grid size-9 shrink-0 place-items-center rounded-lg bg-muted">
            <Icon aria-hidden="true" className="size-5" />
          </div>
          <div className="min-w-0 flex-1">
            <CardTitle className="break-words text-sm">{entry.title}</CardTitle>
            <CardDescription className="break-words text-xs">{entry.subtitle} · {entry.runtime_label}</CardDescription>
          </div>
        </CardHeader>
        <CardFooter className="mt-auto justify-between px-4">
          <MarketStatusBadge state={entry.state} ready={ready} />
          {!pending && <IconArrowRight aria-hidden="true" className="size-4 text-muted-foreground" />}
        </CardFooter>
      </Card>
    </button>
  )
}

const groups = [
  { group: 'vendor', title: 'Vendor presets' },
  { group: 'choose_provider', title: 'Choose your provider' },
] as const

export function MarketGallery({ entries, selected, ready, onPick, panel }: {
  entries: SetupPreset[]
  selected: SetupPreset['id'] | null
  ready: boolean
  onPick: (entry: SetupPreset) => void
  panel: ReactNode
}) {
  const [search, setSearch] = useState('')
  const term = search.trim().toLowerCase()
  const visible = entries.filter(entry => entry.lifecycle === 'current' && (
    !term || [entry.title, entry.subtitle, entry.runtime_label, ...entry.search_aliases]
      .some(value => value.toLowerCase().includes(term))
  ))
  const selectedVisible = visible.some(entry => entry.id === selected)
  const panelSlot = (
    <div className="col-span-full min-w-0 xl:col-span-1 xl:col-start-3 xl:row-span-8 xl:row-start-1">
      {panel}
    </div>
  )

  return (
      <div className={cn(
        'grid grid-cols-1 items-start gap-3 sm:grid-cols-2',
        panel && 'xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_minmax(20rem,0.95fr)]',
      )}>
      <div className="relative col-span-full xl:col-span-2">
        <IconSearch aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
        <Input
          aria-label="Search presets"
          className="h-10 pl-9"
          onChange={event => setSearch(event.target.value)}
          placeholder="Search presets"
          type="search"
          value={search}
        />
      </div>
      {!visible.length && <p className="col-span-full py-6 text-sm text-muted-foreground xl:col-span-2">
        No presets match your search.
      </p>}
      {groups.map(({ group, title }) => {
        const groupEntries = visible.filter(entry => entry.group === group)
        return groupEntries.length > 0 && (
          <Fragment key={group}>
            <h3 className="col-span-full pt-2 text-sm font-medium xl:col-span-2">{title}</h3>
            {groupEntries.map(entry => (
              <Fragment key={entry.id}>
                <MarketCard entry={entry} selected={entry.id === selected} ready={entry.id === selected && ready} onPick={onPick} />
                {entry.id === selected && panelSlot}
              </Fragment>
            ))}
            {groupEntries.length % 2 === 1 && <span className="hidden sm:block" aria-hidden="true" />}
          </Fragment>
        )
      })}
      {!selectedVisible && panelSlot}
    </div>
  )
}
