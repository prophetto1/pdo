/**
 * Catalogue search, category pills and size/date formatting.
 *
 * Look and feel follows Lia's project Skills hub (itself Lia's rendition of
 * the JWC Library Skills index). Controls are PDO's shared shadcn primitives:
 * InputGroup for search and Badge buttons for the category pills.
 */
import { Search } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { InputGroup, InputGroupAddon, InputGroupInput } from '@/components/ui/input-group'
import { cn } from '@/lib/cn'

const CATEGORY_LABELS: Record<string, string> = {
  'ai-ml': 'AI & ML',
  frontend: 'Frontend',
  backend: 'Backend',
  database: 'Database',
  devops: 'DevOps',
  testing: 'Testing',
  security: 'Security',
  integrations: 'Integrations',
  documents: 'Documents',
  custom: 'Custom',
  research: 'Research',
}

export function skillCategoryLabel(id: string): string {
  if (id === 'all') return 'All'
  const known = CATEGORY_LABELS[id]
  if (known) return known
  return id
    .split(/[-_\s]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

export function skillContentBytes(content: string | null | undefined): number {
  if (!content) return 0
  return new TextEncoder().encode(content).length
}

export function formatSkillSize(content: string | null | undefined): string {
  if (!content) return '—'
  const bytes = skillContentBytes(content)
  if (bytes < 1024) return `${bytes} B`
  return `${(bytes / 1024).toFixed(1)} KB`
}

export function formatSkillDate(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
}

/** Skill search; sits at the start of the filter card. */
export function SkillSearch({
  value,
  onChange,
  className,
}: {
  value: string
  onChange: (value: string) => void
  className?: string
}) {
  return (
    <InputGroup className={className}>
      <InputGroupInput
        type="text"
        placeholder="Search name, description, category or tag..."
        aria-label="Search skills"
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      <InputGroupAddon>
        <Search />
      </InputGroupAddon>
    </InputGroup>
  )
}

/** One category at a time; pill buttons scroll sideways when they run out of room. */
export function SkillCategoryFilter({
  value,
  onChange,
  categories,
  counts,
}: {
  value: string
  onChange: (id: string) => void
  categories: string[]
  counts?: Record<string, number>
}) {
  const ids = ['all', ...categories]
  return (
    <div
      aria-label="Skill categories"
      className="no-scrollbar flex w-full items-center gap-1.5 overflow-x-auto pb-0.5"
      role="group"
    >
      {ids.map((id) => {
        const active = value === id
        return (
          <Badge
            key={id}
            render={
              <button
                type="button"
                aria-pressed={active}
                onClick={() => onChange(id)}
              />
            }
            variant="secondary"
            className={cn(
              'h-6 shrink-0 cursor-pointer gap-1.5 rounded-full border-0 px-2.5 font-mono text-[10.5px] font-normal transition-colors',
              active
                ? 'bg-foreground text-background hover:bg-foreground'
                : 'bg-muted text-muted-foreground hover:text-foreground',
            )}
          >
            {skillCategoryLabel(id)}
            {counts && typeof counts[id] === 'number' ? (
              <span className="tabular-nums opacity-70">{counts[id]}</span>
            ) : null}
          </Badge>
        )
      })}
    </div>
  )
}
