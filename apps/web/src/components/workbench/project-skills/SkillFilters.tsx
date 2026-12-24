/**
 * Catalogue search and category filter.
 *
 * Visual model: JWC Library Skills (dense list, search plus category chips
 * with counts). Controls are PDO's shared shadcn primitives: InputGroup for
 * search and ToggleGroup for the single-select category row.
 */
import { Search } from 'lucide-react'

import { InputGroup, InputGroupAddon, InputGroupInput } from '@/components/ui/input-group'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'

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

/** Skill search; sits at the start of the filter bar. */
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
        placeholder="Search skills..."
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

/** One category at a time; the row scrolls sideways when it runs out of room. */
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
    <ToggleGroup
      type="single"
      size="sm"
      value={value}
      onValueChange={(next) => {
        const picked = Array.isArray(next) ? next[0] : next
        if (picked) onChange(picked)
      }}
      className="no-scrollbar w-full justify-start overflow-x-auto pb-0.5"
    >
      {ids.map((id) => (
        <ToggleGroupItem
          key={id}
          value={id}
          className="shrink-0 gap-1.5 text-xs text-muted-foreground data-[state=on]:text-foreground"
        >
          {skillCategoryLabel(id)}
          {counts && typeof counts[id] === 'number' ? (
            <span className="text-muted-foreground tabular-nums">{counts[id]}</span>
          ) : null}
        </ToggleGroupItem>
      ))}
    </ToggleGroup>
  )
}
