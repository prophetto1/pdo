/**
 * Catalogue search and category filter.
 *
 * Port of OpenAgents `workspace/frontend/components/skills/skill-filters.tsx`
 * (Apache-2.0, commit 4d8890c382ae0951ee29090ace8d292232099a3c): the search is
 * an input group with the icon as an addon, and the category row is a single
 * ToggleGroup that scrolls sideways instead of wrapping.
 *
 * Difference: the donor renders a fixed CATEGORIES catalogue; PDO's categories
 * come from the project's own skills, so the list is data-driven and each id
 * falls back to a grid icon when it is not one of the donor's built-in ids.
 */
import {
  Brain,
  Database,
  FileText,
  FlaskConical,
  LayoutGrid,
  Package,
  Palette,
  Plug,
  Rocket,
  Search,
  Server,
  ShieldCheck,
  Sparkles,
  type LucideIcon,
} from 'lucide-react'

import { InputGroup, InputGroupAddon, InputGroupInput } from '@/components/ui/input-group'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'

const CATEGORY_ICONS: Record<string, LucideIcon> = {
  all: LayoutGrid,
  'ai-ml': Brain,
  frontend: Palette,
  backend: Server,
  database: Database,
  devops: Rocket,
  testing: FlaskConical,
  security: ShieldCheck,
  integrations: Plug,
  documents: FileText,
  custom: Package,
}

function categoryLabel(id: string): string {
  return id === 'all' ? 'All' : id.charAt(0).toUpperCase() + id.slice(1)
}

/** Skill search; the header holds it on wide screens. */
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
        placeholder="Search skills"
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
}: {
  value: string
  onChange: (id: string) => void
  categories: string[]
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
      {ids.map((id) => {
        const Icon = CATEGORY_ICONS[id] ?? LayoutGrid
        return (
          <ToggleGroupItem
            key={id}
            value={id}
            className="shrink-0 text-xs text-muted-foreground data-[state=on]:text-foreground"
          >
            <Icon data-icon="inline-start" />
            {categoryLabel(id)}
          </ToggleGroupItem>
        )
      })}
    </ToggleGroup>
  )
}
