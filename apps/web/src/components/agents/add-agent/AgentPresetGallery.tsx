// Adapted from the OpenAgents launcher Marketplace page and use-marketplace.ts (MIT package).
import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowLeft, Search } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { SetupPreset, SetupPresets } from '@/lib/agent-capabilities-api'
import { featuredOrder, isAvailable, matchesCategory, matchesSearch, titleOf,
  type Category, type MarketplaceSort, type MarketplaceView, type StatusFilter } from './marketplace/entry-meta'
import { MarketplaceDetail } from './marketplace/marketplace-detail'
import { MarketplaceGrid } from './marketplace/marketplace-grid'
import { MarketplaceHero } from './marketplace/marketplace-hero'
import { MarketplaceTable } from './marketplace/marketplace-table'
import { MarketplaceToolbar } from './marketplace/marketplace-toolbar'

export function MarketGallery({ catalog, active, checking, onCancel, cancelLabel = 'Back to agents', onPick, onRecheck, readOnly = false }: {
  catalog: SetupPresets
  active: boolean
  checking: boolean
  onCancel?: () => void
  cancelLabel?: string
  onPick: (entry: SetupPreset) => void
  onRecheck: () => void
  readOnly?: boolean
}) {
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState<Category>('all')
  const [sort, setSort] = useState<MarketplaceSort>('featured')
  const [view, setView] = useState<MarketplaceView>('grid')
  const [status, setStatus] = useState<StatusFilter>('all')
  const [detailId, setDetailId] = useState<string>()
  const priorFocus = useRef<HTMLElement | null>(null)
  const restoreFocus = useRef(false)
  const ranked = useMemo(() => [...catalog.items].sort(featuredOrder), [catalog.items])
  const query = search.trim().toLowerCase()
  const rows = ranked.filter(entry =>
    (!query || matchesSearch(entry, query)) && matchesCategory(entry, category)
    && (status === 'all' || (status === 'available' ? isAvailable(entry) : entry.state === 'detected')),
  )
  if (sort === 'name') rows.sort((a, b) => titleOf(a).localeCompare(titleOf(b)))
  const detail = ranked.find(entry => entry.id === detailId)
  useEffect(() => {
    if (active && !detail && restoreFocus.current) {
      priorFocus.current?.focus()
      restoreFocus.current = false
    }
  }, [active, detail])

  function open(entry: SetupPreset) {
    priorFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setDetailId(entry.id)
  }

  function backFromDetails() {
    restoreFocus.current = true
    setDetailId(undefined)
  }

  function add(entry: SetupPreset) {
    if (isAvailable(entry) && entry.state !== 'install_required') {
      setDetailId(undefined)
      onPick(entry)
    }
  }

  return (
    <section className="grid min-w-0 gap-4" aria-label="Browse and connect agents">
      <div className="grid min-w-0 gap-5 data-[hidden=true]:hidden" data-hidden={Boolean(detail)} hidden={Boolean(detail)}>
        <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-base font-semibold">Agent Marketplace</h1>
            {onCancel && <Button type="button" size="sm" variant="ghost" onClick={onCancel}><ArrowLeft /> {cancelLabel}</Button>}
          </div>
          <div role="group" aria-label="Filter by runtime status" className="flex min-w-0 flex-wrap items-center gap-1">
            <Button type="button" size="sm" variant="ghost" aria-pressed={status === 'available'}
              onClick={() => setStatus(value => value === 'available' ? 'all' : 'available')}>
              {ranked.filter(isAvailable).length} available
            </Button>
            <Button type="button" size="sm" variant="ghost" aria-pressed={status === 'installed'}
              onClick={() => setStatus(value => value === 'installed' ? 'all' : 'installed')}>
              {ranked.filter(entry => entry.state === 'detected').length} installed
            </Button>
          </div>
        </div>
        {catalog.host.attachment === 'required' && <p role="status" className="rounded-md border border-border bg-muted/40 p-3 text-sm">
          Attach this project to the local PDO runtime to set up an agent.
          <Button type="button" className="ml-2" size="sm" variant="outline" disabled={checking} onClick={onRecheck}>Recheck</Button>
        </p>}
        <MarketplaceHero catalog={ranked} active={active && !detail} onOpen={open} />
        <MarketplaceToolbar entries={ranked} category={category} onCategoryChange={setCategory}
          search={search} onSearchChange={setSearch} sort={sort} onSortChange={setSort} view={view} onViewChange={setView} />
        {rows.length ? view === 'grid'
          ? <MarketplaceGrid rows={rows} onOpen={open} onAdd={add} readOnly={readOnly} />
          : <MarketplaceTable rows={rows} onOpen={open} onAdd={add} readOnly={readOnly} />
          : <div className="grid justify-items-center gap-2 rounded-xl border border-dashed px-4 py-8 text-sm" role="status">
            <Search className="size-5 text-muted-foreground" aria-hidden="true" />
            <p>{ranked.length ? 'No agents match these filters.' : 'No agents are available to browse.'}</p>
            {ranked.length > 0 && <Button type="button" variant="outline" size="sm"
              onClick={() => { setSearch(''); setCategory('all'); setStatus('all') }}>Clear filters</Button>}
          </div>}
      </div>
      {detail && <MarketplaceDetail entry={detail} checking={checking} onBack={backFromDetails}
        onAdd={() => add(detail)} onRecheck={onRecheck} readOnly={readOnly} />}
    </section>
  )
}
