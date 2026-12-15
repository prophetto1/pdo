/**
 * Project Skill Hub surface.
 *
 * Composition adapted from OpenAgents' skills/skills-view.tsx (Apache-2.0,
 * pinned in apps/web/third-party/openagents/project-skills.json): header with
 * catalogue count, search, category filter bar, responsive card grid, and an
 * empty state that clears the filters. PDO drops the public registry,
 * leaderboard, featured section and upload-to-registry flow.
 */
import { LayoutGrid, Sparkles, Upload } from 'lucide-react'
import { useMemo, useState } from 'react'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import {
  projectSkillCategories,
  useProjectSkills,
} from '@/hooks/use-project-skills'
import { errorMessage } from '@/lib/pdo-api'
import type { ProjectSkill } from '@/lib/project-skills-api'

import { ProjectSkillCard, SKILL_GRID_CLASS } from './ProjectSkillCard'
import { ProjectSkillUploadDialog } from './ProjectSkillUploadDialog'
import { ProjectSkillDetailDialog } from './ProjectSkillDetailDialog'
import { SkillCategoryFilter, SkillSearch } from './SkillFilters'

export function ProjectSkillsHub({
  organizationPublicId,
  projectPublicId,
  onSelectSkill,
}: {
  organizationPublicId: string
  projectPublicId: string
  onSelectSkill?: (skill: ProjectSkill) => void
}) {
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('all')
  const [selectedSkill, setSelectedSkill] = useState<ProjectSkill | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const query = useProjectSkills(organizationPublicId, projectPublicId, {
    search,
    category,
  })

  const skills = query.data ?? []
  const categories = useMemo(() => projectSkillCategories(skills), [skills])
  const activeCategory = categories.includes(category) ? category : 'all'
  const visible = useMemo(
    () => (activeCategory === 'all' ? skills : skills.filter((s) => s.category === activeCategory)),
    [skills, activeCategory],
  )

  return (
    <section
      aria-label="Project Skill Hub"
      className="@container/skills flex h-full min-h-0 min-w-0 flex-col"
    >
      <header className="flex shrink-0 flex-wrap items-center gap-3 border-b px-4 py-3">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <Badge variant="outline">{skills.length}</Badge>
        </div>
        <SkillSearch value={search} onChange={setSearch} className="w-48 shrink-0 lg:w-56" />
        <Button size="sm" onClick={() => setCreateOpen(true)}>
          <Upload aria-hidden />
          Upload skill
        </Button>
      </header>

      {categories.length > 1 ? (
        <div className="shrink-0 border-b px-4 py-2">
          <SkillCategoryFilter value={activeCategory} onChange={setCategory} categories={categories} />
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        {query.isPending ? (
          <div className={SKILL_GRID_CLASS}>
            {Array.from({ length: 6 }).map((_, index) => (
              <Skeleton key={index} className="h-32 w-full rounded-xl" />
            ))}
          </div>
        ) : query.isError ? (
          <Alert variant="destructive">
            <LayoutGrid aria-hidden />
            <AlertTitle>Could not load project skills</AlertTitle>
            <AlertDescription>{errorMessage(query.error)}</AlertDescription>
          </Alert>
        ) : visible.length === 0 ? (
          <Empty className="h-full">
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <Sparkles aria-hidden />
              </EmptyMedia>
              <EmptyTitle>No skills match</EmptyTitle>
              <EmptyDescription>
                {skills.length === 0
                  ? 'This project has no skills yet.'
                  : 'Nothing matches the current search and category.'}
              </EmptyDescription>
            </EmptyHeader>
            {skills.length > 0 ? (
              <EmptyContent>
                <button
                  type="button"
                  className="text-sm underline underline-offset-4"
                  onClick={() => {
                    setSearch('')
                    setCategory('all')
                  }}
                >
                  Clear filters
                </button>
              </EmptyContent>
            ) : null}
          </Empty>
        ) : (
          <div className={SKILL_GRID_CLASS}>
            {visible.map((skill) => (
              <ProjectSkillCard
                key={skill.id}
                skill={skill}
                onSelect={(next) => {
                  setSelectedSkill(next)
                  onSelectSkill?.(next)
                }}
              />
            ))}
          </div>
        )}
      </div>

      <ProjectSkillDetailDialog
        organizationPublicId={organizationPublicId}
        projectPublicId={projectPublicId}
        skill={selectedSkill}
        onClose={() => setSelectedSkill(null)}
      />
      <ProjectSkillUploadDialog
        organizationPublicId={organizationPublicId}
        projectPublicId={projectPublicId}
        open={createOpen}
        onOpenChange={setCreateOpen}
      />
    </section>
  )
}
