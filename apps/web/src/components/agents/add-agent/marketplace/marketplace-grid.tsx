// Adapted from OpenAgents launcher marketplace-grid.tsx, agent-status-badge.tsx and agent-action-button.tsx (MIT package).
import { Download, ArrowRight, SlidersHorizontal } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardAction, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '@/components/ui/card'
import type { SetupPreset } from '@/lib/agent-capabilities-api'
import { cn } from '@/lib/cn'

import { AgentIcon } from './agent-icon'
import { describeEntry, isAvailable, runtimeOf, statusOf, titleOf } from './entry-meta'

export type MarketplaceActions = {
  onOpen: (entry: SetupPreset) => void
  onAdd: (entry: SetupPreset) => void
  readOnly?: boolean
}

export function MarketplaceGrid({ rows, ...actions }: { rows: SetupPreset[] } & MarketplaceActions) {
  return <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
    {rows.map(entry => <AgentCard key={entry.id} entry={entry} {...actions} />)}
  </div>
}

function AgentCard({ entry, onOpen, onAdd, readOnly }: { entry: SetupPreset } & MarketplaceActions) {
  const open = () => {
    if (isAvailable(entry) && entry.state !== 'install_required') onAdd(entry)
    else onOpen(entry)
  }
  return (
    <Card data-testid={'agent-card-' + entry.id}
      data-installed={entry.state === 'detected'}
      className="min-w-0 gap-3 overflow-hidden py-0 text-sm shadow-none transition-colors hover:border-foreground/25">
      <CardHeader className="gap-x-2 gap-y-1 px-3 pt-3">
        <CardTitle className="min-w-0">
          <button type="button" onClick={open} className="flex min-w-0 items-center gap-2 rounded text-left leading-snug outline-offset-2 hover:underline">
            <AgentIcon icon={entry.marketplace?.icon} />
            <span className="break-words">{titleOf(entry)}</span>
          </button>
        </CardTitle>
        <CardDescription className="truncate font-mono text-xs">{runtimeOf(entry)}</CardDescription>
        <CardAction className="row-span-1"><AgentStatusBadge entry={entry} /></CardAction>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col gap-2.5 px-3">
        <p className="m-0 line-clamp-2 text-xs leading-relaxed text-muted-foreground">{describeEntry(entry)}</p>
        <MarketplaceTags entry={entry} />
      </CardContent>
      <CardFooter className="mt-auto justify-between gap-2 border-t px-3 py-2.5 [.border-t]:pt-2.5">
        <span className="min-w-0 truncate text-xs text-muted-foreground">{entry.marketplace?.vendor || entry.subtitle}</span>
        <AgentActionButton entry={entry} onAdd={onAdd} onOpen={onOpen} readOnly={readOnly} />
      </CardFooter>
    </Card>
  )
}

export function MarketplaceTags({ entry }: { entry: SetupPreset }) {
  const tags = entry.marketplace?.tags.slice(0, 3)
  return tags?.length ? <div className="flex flex-wrap gap-1">
    {tags.map(tag => <Badge key={tag} variant="secondary" className="font-mono">{tag}</Badge>)}
  </div> : null
}

export function AgentStatusBadge({ entry }: { entry: SetupPreset }) {
  return <span className="inline-flex items-center gap-1.5 rounded-full border border-border px-1.5 py-0.5 text-xs leading-tight text-muted-foreground">
    <span aria-hidden="true" className={cn('size-1.5 shrink-0 rounded-full',
      entry.state === 'detected' ? 'bg-emerald-500' : 'bg-muted-foreground/65')} />
    {statusOf(entry)}
  </span>
}

export function AgentActionButton({ entry, onOpen, onAdd, readOnly }: { entry: SetupPreset } & MarketplaceActions) {
  if (readOnly) return null
  const installed = entry.state === 'detected'
  const available = isAvailable(entry)
  const install = entry.state === 'install_required'
  const shared = entry.reason_code === 'pdo-shared'
  const unshared = entry.reason_code === 'pdo-not-shared'
  const detailsLabel = install ? 'Install' : installed || entry.state === 'choose_model' ? 'Manage' : 'Details'
  const primaryLabel = unshared ? 'Share' : shared ? 'Configure' : entry.state === 'connect_account' ? 'Set up' : 'Add'
  return <div className="flex shrink-0 items-center gap-1">
    {available && !install && <Button type="button" size="sm" variant={installed ? 'secondary' : 'outline'}
      onClick={() => onAdd(entry)} aria-label={primaryLabel + ' ' + titleOf(entry)}>
      {primaryLabel}<ArrowRight aria-hidden="true" />
    </Button>}
    <Button type="button" size="sm" variant="outline" onClick={() => onOpen(entry)}
      aria-label={detailsLabel + ' ' + titleOf(entry)}>
      {install ? <Download aria-hidden="true" /> : installed ? <SlidersHorizontal aria-hidden="true" /> : null}
      {detailsLabel}
    </Button>
  </div>
}
