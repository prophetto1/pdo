// Adapted from OpenAgents launcher marketplace-toolbar.tsx and marketplace-categories.tsx (MIT package).
import { LayoutGrid, List, Search, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { cn } from '@/lib/cn'
import type { SetupPreset } from '@/lib/agent-capabilities-api'
import { categories, matchesCategory, type Category, type MarketplaceSort, type MarketplaceView } from './entry-meta'

export function MarketplaceToolbar({ entries, category, onCategoryChange, search, onSearchChange, sort, onSortChange, view, onViewChange }: {
  entries: SetupPreset[]
  category: Category
  onCategoryChange: (value: Category) => void
  search: string
  onSearchChange: (value: string) => void
  sort: MarketplaceSort
  onSortChange: (value: MarketplaceSort) => void
  view: MarketplaceView
  onViewChange: (value: MarketplaceView) => void
}) {
  const choices = categories.filter(([key]) => key === 'all' || entries.some(entry => matchesCategory(entry, key)))
  return (
    <div className="flex min-w-0 flex-wrap items-center justify-between gap-3 py-1">
      <div role="group" aria-label="Agent categories" className="flex min-w-0 flex-wrap items-center gap-1">
        {choices.map(([value, label]) => (
          <button type="button" key={value} aria-pressed={category === value}
            className={cn('border-b-2 px-2 py-1.5 text-sm outline-offset-2 hover:text-foreground',
              category === value ? 'border-foreground text-foreground' : 'border-transparent text-muted-foreground')}
            onClick={() => onCategoryChange(value)}>{label}</button>
        ))}
      </div>
      <div className="flex w-full min-w-0 flex-wrap items-center gap-2 sm:w-auto">
        <div className="relative min-w-36 basis-full sm:w-64 sm:basis-auto">
          <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input aria-label="Search agents" placeholder="Search agents, vendors, tags…" className="h-8 w-full pr-8 pl-8"
            value={search} onChange={event => onSearchChange(event.target.value)} />
          {search && <Button type="button" size="icon-sm" variant="ghost" aria-label="Clear search"
            className="absolute top-0 right-0 size-8" onClick={() => onSearchChange('')}><X /></Button>}
        </div>
        <Select value={sort} onValueChange={value => { if (value === 'featured' || value === 'name') onSortChange(value) }}>
          <SelectTrigger className="h-8 w-36" aria-label="Sort agents"><SelectValue>{sort === 'featured' ? 'Sort: Featured' : 'Sort: Name'}</SelectValue></SelectTrigger>
          <SelectContent>
            <SelectItem value="featured">Featured</SelectItem>
            <SelectItem value="name">Name</SelectItem>
            <SelectItem value="popular" disabled>Popular · unavailable</SelectItem>
            <SelectItem value="newest" disabled>Newest · unavailable</SelectItem>
          </SelectContent>
        </Select>
        <div role="group" aria-label="Marketplace view" className="flex shrink-0 overflow-hidden rounded-md border border-border">
          <Button type="button" variant={view === 'grid' ? 'secondary' : 'ghost'} className="size-8 rounded-none"
            aria-label="Grid view" aria-pressed={view === 'grid'} size="icon-sm" onClick={() => onViewChange('grid')}><LayoutGrid /></Button>
          <Button type="button" variant={view === 'list' ? 'secondary' : 'ghost'} className="size-8 rounded-none"
            aria-label="List view" aria-pressed={view === 'list'} size="icon-sm" onClick={() => onViewChange('list')}><List /></Button>
        </div>
      </div>
    </div>
  )
}
