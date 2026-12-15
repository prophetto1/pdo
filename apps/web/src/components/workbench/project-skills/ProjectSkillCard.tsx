/**
 * Skill card.
 *
 * Port of OpenAgents `workspace/frontend/components/skills/skill-card.tsx`
 * (Apache-2.0, commit 4d8890c382ae0951ee29090ace8d292232099a3c). Kept exactly:
 * the logo tile with a package mark fallback, the explicit per-breakpoint column
 * counts (auto-fill packs ever-smaller cards on wide displays), the whole-card
 * button so nothing depends on hover, the name/description header, the tag row,
 * and the quiet footer naming the skill's identity.
 *
 * Dropped: the Official badge, install counts and the upstream source footer —
 * those describe registry packages, which PDO does not have.
 */
import { Package } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { cn } from '@/lib/cn'
import type { ProjectSkill } from '@/lib/project-skills-api'

// Explicit column counts per breakpoint rather than `auto-fill,minmax(…)`, as in
// the donor: a stepped count holds each card around 340-390px at every size.
export const SKILL_GRID_CLASS =
  'grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 2xl:gap-5'

const LOGO_SIZES = {
  sm: { box: 'size-8 rounded-md', mark: 'size-4' },
  md: { box: 'size-11 rounded-lg', mark: 'size-5' },
  lg: { box: 'size-12 rounded-xl', mark: 'size-7' },
} as const

/** A skill's logo tile; project skills carry no remote logo, so they get a package mark. */
export function ProjectSkillLogo({
  size = 'md',
}: {
  size?: keyof typeof LOGO_SIZES
}) {
  const { box, mark } = LOGO_SIZES[size]
  return (
    <div className={cn('flex shrink-0 items-center justify-center bg-muted/60', box)}>
      <Package className={cn('text-muted-foreground', mark)} />
    </div>
  )
}

export function ProjectSkillCard({
  skill,
  onSelect,
}: {
  skill: ProjectSkill
  onSelect: (skill: ProjectSkill) => void
}) {
  return (
    <button
      type="button"
      onClick={() => onSelect(skill)}
      className="group rounded-xl text-left outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
    >
      <Card className="h-full gap-3 transition-colors group-hover:bg-muted/50">
        <CardHeader className="flex items-start gap-3">
          <ProjectSkillLogo />
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <CardTitle className="truncate text-sm">{skill.name}</CardTitle>
            <CardDescription className="line-clamp-2 text-xs leading-relaxed">
              {skill.summary || 'No summary yet.'}
            </CardDescription>
          </div>
        </CardHeader>
        {skill.tags.length > 0 ? (
          <CardContent className="flex flex-wrap gap-1.5">
            {skill.tags.map((tag) => (
              <Badge key={tag} variant="secondary">
                {tag}
              </Badge>
            ))}
          </CardContent>
        ) : null}
        <CardContent className="mt-auto text-xs text-muted-foreground">
          {skill.category} · {skill.slug}
        </CardContent>
      </Card>
    </button>
  )
}
