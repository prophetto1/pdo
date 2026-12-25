/**
 * Project Skill Hub surface.
 *
 * Look and feel follows Lia's project Skills hub (Lia's rendition of the JWC
 * Library Skills index): compact title row, one filter card (search, labelled
 * selects, pill category chips with counts), paged dense row list with mono
 * pills, and the Library-style skill detail view on selection.
 *
 * Built from PDO's shared shadcn primitives (InputGroup, Select, Popover,
 * Checkbox, Item, Badge, Button, Pagination, Empty, Skeleton, Alert). The
 * project-skills API is unchanged; tag filtering, sorting and paging are
 * presentation state over the fetched catalogue. Tags are multi-valued and
 * filter with OR within tags, AND with the single category shelf.
 */
import {
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  Sparkles,
  Upload,
} from 'lucide-react'
import { Fragment, useDeferredValue, useMemo, useState } from 'react'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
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
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { projectSkillCategories, useProjectSkills } from '@/hooks/use-project-skills'
import { cn } from '@/lib/cn'
import { errorMessage } from '@/lib/pdo-api'
import type { ProjectSkill } from '@/lib/project-skills-api'

import { ProjectSkillDetailDialog } from './ProjectSkillDetailDialog'
import { ProjectSkillUploadDialog } from './ProjectSkillUploadDialog'
import {
  formatSkillSize,
  SkillCategoryFilter,
  skillCategoryLabel,
  SkillSearch,
} from './SkillFilters'
import { SkillCategoryPill, SkillTagPill } from './skill-pills'

const PER_PAGE_OPTIONS = ['24', '48', '96'] as const

type SortMode = 'name-asc' | 'name-desc' | 'updated-desc' | 'category-asc'

const SORT_OPTIONS: { value: SortMode; label: string }[] = [
  { value: 'name-asc', label: 'Name A-Z' },
  { value: 'name-desc', label: 'Name Z-A' },
  { value: 'updated-desc', label: 'Recently updated' },
  { value: 'category-asc', label: 'Category' },
]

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
  const [selectedTags, setSelectedTags] = useState<string[]>([])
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
  const activeTags = useMemo(
    () => selectedTags.filter((tag) => tags.includes(tag)),
    [selectedTags, tags],
  )
  const tagCounts = useMemo<Record<string, number>>(() => {
    const counts: Record<string, number> = {}
    for (const skill of skills) {
      for (const tag of new Set(skill.tags)) {
        counts[tag] = (counts[tag] ?? 0) + 1
      }
    }
    return counts
  }, [skills])

  const tagFiltered = useMemo(
    () =>
      activeTags.length === 0
        ? skills
        : skills.filter((skill) => activeTags.some((tag) => skill.tags.includes(tag))),
    [skills, activeTags],
  )

  const categoryCounts = useMemo<Record<string, number>>(() => {
    const counts: Record<string, number> = { all: tagFiltered.length }
    for (const skill of tagFiltered) {
      counts[skill.category] = (counts[skill.category] ?? 0) + 1
    }
    return counts
  }, [tagFiltered])

  const visible = useMemo(() => {
    const filtered = tagFiltered.filter(
      (skill) => activeCategory === 'all' || skill.category === activeCategory,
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
  }, [tagFiltered, activeCategory, sort])

  const perPage = Number(perPageValue) || 24
  const pageCount = Math.max(1, Math.ceil(visible.length / perPage))
  const activePage = Math.min(page, pageCount)
  const start = (activePage - 1) * perPage
  const pageRows = visible.slice(start, start + perPage)
  const hasActiveFilters =
    search.trim() !== '' || activeCategory !== 'all' || activeTags.length > 0

  const clearFilters = () => {
    setSearch('')
    setCategory('all')
    setSelectedTags([])
    setPage(1)
  }

  return (
    <section
      aria-label="Project Skill Hub"
      className="@container/skills flex h-full min-h-0 min-w-0 flex-col overflow-hidden"
    >
      <header className="flex shrink-0 items-center justify-between gap-3 px-5 pt-4 pb-3">
        <div className="flex min-w-0 items-baseline gap-2.5">
          <h1 className="m-0 text-[26px] leading-tight font-bold tracking-[-0.025em]">
            Skills
          </h1>
          <span className="text-xs text-muted-foreground tabular-nums">
            {skills.length} {skills.length === 1 ? 'skill' : 'skills'}
          </span>
        </div>
        <Button size="sm" type="button" className="shrink-0" onClick={() => setCreateOpen(true)}>
          <Upload aria-hidden />
          Upload skill
        </Button>
      </header>

      <div className="mx-5 shrink-0 space-y-2.5 rounded-xl border bg-card p-3">
        <div className="flex flex-wrap items-center gap-2">
          <SkillSearch
            value={search}
            onChange={(next) => {
              setSearch(next)
              setPage(1)
            }}
            className="w-full min-w-[200px] flex-1 sm:max-w-[300px]"
          />
          <div className="flex items-center gap-1.5">
            <span className="shrink-0 text-xs text-muted-foreground">Tags</span>
            <Popover>
              <PopoverTrigger asChild>
                <Button
                  variant="outline"
                  size="sm"
                  aria-label="Filter by tags"
                  className="min-w-[108px] justify-between gap-1.5"
                >
                  {activeTags.length === 0 ? 'All tags' : `Tags (${activeTags.length})`}
                </Button>
              </PopoverTrigger>
              <PopoverContent align="start" className="w-64 p-2">
                <div className="flex items-center justify-between gap-2 px-1 pb-1.5">
                  <span className="text-xs font-medium">Related tags</span>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-6 px-2 text-xs"
                    disabled={activeTags.length === 0}
                    onClick={() => {
                      setSelectedTags([])
                      setPage(1)
                    }}
                  >
                    Clear
                  </Button>
                </div>
                <div className="max-h-64 space-y-0.5 overflow-y-auto">
                  {tags.map((name) => (
                    <label
                      key={name}
                      className="flex cursor-pointer items-center gap-2 rounded-sm px-1.5 py-1 text-xs hover:bg-accent"
                    >
                      <Checkbox
                        checked={activeTags.includes(name)}
                        onCheckedChange={(checked) => {
                          setSelectedTags((current) => {
                            const base = current.filter((tag) => tags.includes(tag))
                            if (checked) {
                              return [...new Set([...base, name])].sort((a, b) =>
                                a.localeCompare(b),
                              )
                            }
                            return base.filter((tag) => tag !== name)
                          })
                          setPage(1)
                        }}
                      />
                      <span className="min-w-0 flex-1 truncate">{name}</span>
                      <span className="text-muted-foreground tabular-nums">
                        {tagCounts[name] ?? 0}
                      </span>
                    </label>
                  ))}
                </div>
              </PopoverContent>
            </Popover>
          </div>
          <div className="flex items-center gap-1.5">
            <span className="shrink-0 text-xs text-muted-foreground">Sort</span>
            <Select
              value={sort}
              onValueChange={(next) => {
                setSort(next as SortMode)
                setPage(1)
              }}
            >
              <SelectTrigger size="sm" aria-label="Sort skills" className="min-w-[130px]">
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
          </div>
          <div className="flex items-center gap-1.5">
            <span className="shrink-0 text-xs text-muted-foreground">Per page</span>
            <Select
              value={perPageValue}
              onValueChange={(next) => {
                setPerPageValue(next)
                setPage(1)
              }}
            >
              <SelectTrigger size="sm" aria-label="Skills per page" className="min-w-[84px]">
                <SelectValue>{perPageValue}</SelectValue>
              </SelectTrigger>
              <SelectContent>
                {PER_PAGE_OPTIONS.map((option) => (
                  <SelectItem key={option} value={option}>
                    {option}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <span className="ms-auto text-[11.5px] text-muted-foreground tabular-nums">
            Showing {visible.length === 0 ? 0 : start + 1}–{Math.min(start + perPage, visible.length)}{' '}
            of {visible.length} {visible.length === 1 ? 'skill' : 'skills'}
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
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 px-5 py-2.5">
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
                    <ChevronLeft aria-hidden />
                    Prev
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
                        variant="ghost"
                        size="sm"
                        className={cn(
                          'h-7 min-w-7 rounded-md px-2 text-xs tabular-nums',
                          entry === activePage
                            ? 'bg-foreground font-semibold text-background hover:bg-foreground'
                            : 'border bg-card text-muted-foreground hover:text-foreground',
                        )}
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
                    Next
                    <ChevronRight aria-hidden />
                  </Button>
                </PaginationItem>
              </PaginationContent>
            </Pagination>
          </nav>
          <span className="text-[11.5px] text-muted-foreground tabular-nums">
            Page {activePage} of {pageCount}
          </span>
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-y-auto px-5 pb-5">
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
          <Empty className="min-h-0 rounded-none py-10">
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
                <Button variant="outline" size="sm" onClick={clearFilters}>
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
                    className="group flex-nowrap items-start rounded-none border-0 px-4 py-3.5 text-left hover:bg-muted focus-visible:bg-muted"
                  >
                    <span className="w-7 shrink-0 pt-0.5 font-mono text-[11px] text-muted-foreground tabular-nums">
                      {String(start + index + 1).padStart(2, '0')}
                    </span>
                    <ItemContent className="min-w-0 gap-0">
                      <ItemTitle className="text-[15px] leading-snug font-bold tracking-tight">
                        {skill.name}
                      </ItemTitle>
                      <ItemDescription className="mt-0.5 line-clamp-2 text-[13px] leading-5">
                        {skill.summary || 'No summary yet.'}
                      </ItemDescription>
                      <div className="mt-2 flex flex-wrap gap-1.5">
                        <SkillCategoryPill>
                          {skillCategoryLabel(skill.category)}
                        </SkillCategoryPill>
                        {skill.tags.map((name) => (
                          <SkillTagPill key={name}>{name}</SkillTagPill>
                        ))}
                      </div>
                    </ItemContent>
                    <ItemActions className="shrink-0 items-start gap-2 pt-0.5 text-[11.5px] text-muted-foreground tabular-nums">
                      <span>{formatSkillSize(skill.latest_version?.content)}</span>
                      <ArrowRight
                        aria-hidden
                        className="mt-0.5 size-3.5 transition-transform group-hover:translate-x-0.5"
                      />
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
