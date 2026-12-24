/**
 * Project Skill Hub surface.
 *
 * Layout follows the JWC Library Skills page: a compact title row, a fixed
 * search/tag/sort/per-page filter bar, category chips with counts, a paged
 * dense list of skill rows, and the skill detail dialog on selection.
 *
 * Built from PDO's shared shadcn primitives (InputGroup, ToggleGroup, Select,
 * Item, Badge, Button, Pagination, Empty, Skeleton, Alert). The underlying
 * project-skills API is unchanged; tag filtering, sorting and paging are
 * presentation state over the fetched project catalogue.
 */
import { ArrowRight, Sparkles, Upload } from 'lucide-react'
import { Fragment, useDeferredValue, useMemo, useState } from 'react'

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
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemGroup,
  ItemSeparator,
  ItemTitle,
} from '@/components/ui/item'
import {
  Pagination,
  PaginationContent,
  PaginationEllipsis,
  PaginationItem,
} from '@/components/ui/pagination'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { projectSkillCategories, useProjectSkills } from '@/hooks/use-project-skills'
import { errorMessage } from '@/lib/pdo-api'
import type { ProjectSkill } from '@/lib/project-skills-api'

import { ProjectSkillUploadDialog } from './ProjectSkillUploadDialog'
import { ProjectSkillDetailDialog } from './ProjectSkillDetailDialog'
import {
  SkillCategoryFilter,
  skillCategoryLabel,
  SkillSearch,
} from './SkillFilters'

const PER_PAGE_OPTIONS = ['24', '48', '96'] as const

type SortMode = 'name-asc' | 'name-desc' | 'updated-desc' | 'category-asc'

const SORT_OPTIONS: { value: SortMode; label: string }[] = [
  { value: 'name-asc', label: 'Name A-Z' },
  { value: 'name-desc', label: 'Name Z-A' },
  { value: 'updated-desc', label: 'Recently updated' },
  { value: 'category-asc', label: 'Category' },
]

function formatSize(skill: ProjectSkill) {
  const content = skill.latest_version?.content
  if (!content) return '—'
  const bytes = new TextEncoder().encode(content).length
  if (bytes < 1024) return `${bytes} B`
  return `${(bytes / 1024).toFixed(1)} KB`
}

function pageList(current: number, count: number): (number | 'ellipsis')[] {
  if (count <= 7) return Array.from({ length: count }, (_, index) => index + 1)
  const pages = new Set<number>([1, count, current - 1, current, current + 1])
  const sorted = [...pages].filter((page) => page >= 1 && page <= count).sort((a, b) => a - b)
  const out: (number | 'ellipsis')[] = []
  sorted.forEach((page, index) => {
    if (index > 0 && page - sorted[index - 1] > 1) out.push('ellipsis')
    out.push(page)
  })
  return out
}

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
  const [tag, setTag] = useState('all')
  const [sort, setSort] = useState<SortMode>('name-asc')
  const [perPageValue, setPerPageValue] = useState<string>(PER_PAGE_OPTIONS[0])
  const [page, setPage] = useState(1)
  const [selectedSkill, setSelectedSkill] = useState<ProjectSkill | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const deferredSearch = useDeferredValue(search)
  const query = useProjectSkills(organizationPublicId, projectPublicId, {
    search: deferredSearch,
  })

  const skills = query.data ?? []
  const categories = useMemo(() => projectSkillCategories(skills), [skills])
  const activeCategory = categories.includes(category) ? category : 'all'
  const tags = useMemo(
    () => [...new Set(skills.flatMap((skill) => skill.tags))].sort((a, b) => a.localeCompare(b)),
    [skills],
  )
  const activeTag = tag === 'all' || tags.includes(tag) ? tag : 'all'

  const categoryCounts = useMemo<Record<string, number>>(() => {
    const counts: Record<string, number> = { all: skills.length }
    for (const skill of skills) {
      counts[skill.category] = (counts[skill.category] ?? 0) + 1
    }
    return counts
  }, [skills])

  const visible = useMemo(() => {
    const filtered = skills.filter(
      (skill) =>
        (activeCategory === 'all' || skill.category === activeCategory) &&
        (activeTag === 'all' || skill.tags.includes(activeTag)),
    )
    return filtered.sort((a, b) => {
      switch (sort) {
        case 'name-desc':
          return b.name.localeCompare(a.name)
        case 'updated-desc':
          return Date.parse(b.updated_at) - Date.parse(a.updated_at)
        case 'category-asc':
          return (
            a.category.localeCompare(b.category) ||
            a.name.localeCompare(b.name)
          )
        default:
          return a.name.localeCompare(b.name)
      }
    })
  }, [skills, activeCategory, activeTag, sort])

  const perPage = Number(perPageValue) || 24
  const pageCount = Math.max(1, Math.ceil(visible.length / perPage))
  const activePage = Math.min(page, pageCount)
  const start = (activePage - 1) * perPage
  const pageRows = visible.slice(start, start + perPage)
  const hasActiveFilters = search.trim() !== '' || activeCategory !== 'all' || activeTag !== 'all'

  const clearFilters = () => {
    setSearch('')
    setCategory('all')
    setTag('all')
    setPage(1)
  }

  return (
    <section
      aria-label="Project Skill Hub"
      className="@container/skills flex h-full min-h-0 min-w-0 flex-col bg-background"
    >
      <header className="flex shrink-0 items-end justify-between gap-3 border-b px-4 py-3">
        <div className="flex min-w-0 items-baseline gap-2">
          <h1 className="text-2xl font-semibold tracking-tight">Skills</h1>
          <span className="text-xs text-muted-foreground tabular-nums">
            {skills.length} {skills.length === 1 ? 'skill' : 'skills'}
          </span>
        </div>
        <Button size="sm" className="shrink-0" onClick={() => setCreateOpen(true)}>
          <Upload aria-hidden />
          Upload skill
        </Button>
      </header>

      <div className="shrink-0 space-y-2 border-b bg-background px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <SkillSearch
            value={search}
            onChange={(next) => {
              setSearch(next)
              setPage(1)
            }}
            className="w-full sm:w-64"
          />
          <Select
            value={activeTag}
            onValueChange={(next) => {
              setTag(next)
              setPage(1)
            }}
          >
            <SelectTrigger size="sm" aria-label="Filter by tag">
              <SelectValue>{activeTag === 'all' ? 'All tags' : activeTag}</SelectValue>
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All tags</SelectItem>
              {tags.map((name) => (
                <SelectItem key={name} value={name}>
                  {name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={sort}
            onValueChange={(next) => {
              setSort(next as SortMode)
              setPage(1)
            }}
          >
            <SelectTrigger size="sm" aria-label="Sort skills">
              <SelectValue>
                {SORT_OPTIONS.find((option) => option.value === sort)?.label ?? 'Sort'}
              </SelectValue>
            </SelectTrigger>
            <SelectContent>
              {SORT_OPTIONS.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={perPageValue}
            onValueChange={(next) => {
              setPerPageValue(next)
              setPage(1)
            }}
          >
            <SelectTrigger size="sm" aria-label="Skills per page">
              <SelectValue>{perPageValue} per page</SelectValue>
            </SelectTrigger>
            <SelectContent>
              {PER_PAGE_OPTIONS.map((option) => (
                <SelectItem key={option} value={option}>
                  {option} per page
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <span className="ms-auto text-xs text-muted-foreground tabular-nums">
            Showing {visible.length === 0 ? 0 : start + 1}–{Math.min(start + perPage, visible.length)} of{' '}
            {visible.length} {visible.length === 1 ? 'skill' : 'skills'}
          </span>
        </div>
        {categories.length > 0 ? (
          <SkillCategoryFilter
            value={activeCategory}
            onChange={(next) => {
              setCategory(next)
              setPage(1)
            }}
            categories={categories}
            counts={categoryCounts}
          />
        ) : null}
      </div>

      {visible.length > 0 ? (
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 px-4 py-2">
          <nav aria-label="Skill pages">
            <Pagination>
              <PaginationContent>
                <PaginationItem>
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={activePage <= 1}
                    onClick={() => setPage((current) => Math.max(1, current - 1))}
                  >
                    ← Prev
                  </Button>
                </PaginationItem>
                {pageList(activePage, pageCount).map((entry, index) =>
                  entry === 'ellipsis' ? (
                    <PaginationItem key={`ellipsis-${index}`}>
                      <PaginationEllipsis />
                    </PaginationItem>
                  ) : (
                    <PaginationItem key={entry}>
                      <Button
                        variant={entry === activePage ? 'secondary' : 'ghost'}
                        size="sm"
                        className="tabular-nums"
                        aria-current={entry === activePage ? 'page' : undefined}
                        onClick={() => setPage(entry)}
                      >
                        {entry}
                      </Button>
                    </PaginationItem>
                  ),
                )}
                <PaginationItem>
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={activePage >= pageCount}
                    onClick={() => setPage((current) => Math.min(pageCount, current + 1))}
                  >
                    Next →
                  </Button>
                </PaginationItem>
              </PaginationContent>
            </Pagination>
          </nav>
          <span className="text-xs text-muted-foreground tabular-nums">
            Page {activePage} of {pageCount}
          </span>
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-4">
        {query.isPending ? (
          <div className="space-y-2">
            {Array.from({ length: 6 }).map((_, index) => (
              <Skeleton key={index} className="h-20 w-full rounded-lg" />
            ))}
          </div>
        ) : query.isError ? (
          <Alert variant="destructive">
            <Sparkles aria-hidden />
            <AlertTitle>Could not load project skills</AlertTitle>
            <AlertDescription>{errorMessage(query.error)}</AlertDescription>
          </Alert>
        ) : visible.length === 0 ? (
          <Empty>
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <Sparkles aria-hidden />
              </EmptyMedia>
              <EmptyTitle>No skills match</EmptyTitle>
              <EmptyDescription>
                {skills.length === 0
                  ? 'This project has no skills yet.'
                  : 'Nothing matches the current search and filters.'}
              </EmptyDescription>
            </EmptyHeader>
            {skills.length > 0 && hasActiveFilters ? (
              <EmptyContent>
                <Button variant="link" size="sm" onClick={clearFilters}>
                  Clear filters
                </Button>
              </EmptyContent>
            ) : null}
          </Empty>
        ) : (
          <div className="overflow-hidden rounded-xl border bg-card">
            <ItemGroup>
              {pageRows.map((skill, index) => (
                <Fragment key={skill.id}>
                  {index > 0 ? <ItemSeparator /> : null}
                  <Item
                    render={
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedSkill(skill)
                          onSelectSkill?.(skill)
                        }}
                      />
                    }
                    className="flex-nowrap items-start rounded-none border-0 px-4 py-3 text-left hover:bg-muted focus-visible:bg-muted"
                  >
                    <span className="w-6 shrink-0 pt-0.5 text-center font-mono text-[11px] text-muted-foreground tabular-nums">
                      {String(start + index + 1).padStart(2, '0')}
                    </span>
                    <ItemContent className="min-w-0 gap-1">
                      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
                        <ItemTitle className="text-sm font-semibold">{skill.name}</ItemTitle>
                        <span className="font-mono text-[11px] text-muted-foreground">
                          {skill.slug}
                        </span>
                      </div>
                      <ItemDescription className="line-clamp-2 text-xs leading-relaxed">
                        {skill.summary || 'No summary yet.'}
                      </ItemDescription>
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        <Badge variant="secondary" className="font-normal">
                          {skillCategoryLabel(skill.category)}
                        </Badge>
                        {skill.tags.map((name) => (
                          <Badge key={name} variant="outline" className="font-normal">
                            {name}
                          </Badge>
                        ))}
                      </div>
                    </ItemContent>
                    <ItemActions className="shrink-0 self-start gap-2 pt-0.5 text-xs text-muted-foreground tabular-nums">
                      <span>{formatSize(skill)}</span>
                      <ArrowRight className="size-3.5" aria-hidden />
                    </ItemActions>
                  </Item>
                </Fragment>
              ))}
            </ItemGroup>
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
