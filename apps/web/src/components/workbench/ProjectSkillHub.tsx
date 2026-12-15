import { useQuery } from '@tanstack/react-query'
import { Bot, Folder, LayoutGrid, Package, Search } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link } from 'react-router'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { projectAgentDetailRoute } from '@/lib/app-routes'
import { PdoApiError, errorMessage } from '@/lib/pdo-api'
import { getProjectCustomizationSection, type ProjectCustomizationItem } from '@/lib/project-customizations-api'
import { filterProjectSkills, projectSkills, type ProjectSkill } from '@/lib/project-skill-inventory'
import { QUERY_KEYS } from '@/lib/query-policy'

// Adapted from OpenAgents under Apache-2.0. Selected files, hashes and PDO
// modifications are recorded in apps/web/third-party/openagents/project-skills.json.
type ProjectScope = { organizationPublicId: string; projectPublicId: string }

function DeclaringAgents({ ids, scope }: { ids: string[]; scope: ProjectScope }) {
  const { organizationPublicId, projectPublicId } = scope
  const roster = useQuery({
    queryKey: QUERY_KEYS.projectCustomizations.section(organizationPublicId, projectPublicId, 'agents'),
    queryFn: () => getProjectCustomizationSection(organizationPublicId, projectPublicId, 'agents'),
    staleTime: 0,
  })
  if (roster.isError) return <p role="alert">Agent details are unavailable.</p>
  if (roster.isFetching || !roster.data) return <p role="status">Loading agents…</p>
  const names = new Map(roster.data.items.flatMap((agent) =>
    agent.agent_public_ids.map((id) => [id, agent.name] as const),
  ))
  return (
    <ul className="grid gap-1">
      {ids.map((id) => <li className="break-all" key={id}>
        {names.has(id) ? <Link className="underline underline-offset-4"
          to={projectAgentDetailRoute({ ...scope, agentPublicId: id })}>{names.get(id)}</Link> : id}
      </li>)}
    </ul>
  )
}

function SkillDetail({ skill, scope, close }: { skill: ProjectSkill; scope: ProjectScope; close: () => void }) {
  const { item, category, title } = skill
  const declared = item.origin === 'agent-declaration'
  return (
    <Dialog open onOpenChange={(open) => { if (!open) close() }}>
      <DialogContent className="max-h-[85dvh] overflow-auto sm:max-w-xl">
        <DialogHeader className="pr-6 text-left">
          <DialogTitle className="break-words">{title}</DialogTitle>
          <DialogDescription>
            {declared ? 'This skill name appears in a project agent manifest.' : 'This skill file belongs to the attached project repository.'}
          </DialogDescription>
        </DialogHeader>
        <dl className="grid gap-4 border-t pt-4 text-sm [&_dt]:mb-1 [&_dt]:text-xs [&_dt]:text-muted-foreground">
          <div><dt>Category</dt><dd className="break-words">{category.label}</dd></div>
          {item.relative_path && <div><dt>Project file</dt><dd className="break-all font-mono text-xs">.pdo/{item.relative_path}</dd></div>}
          {declared && <div><dt>Declared by</dt><dd><DeclaringAgents ids={item.agent_public_ids} scope={scope} /></dd></div>}
          <div><dt>Version assignment</dt><dd>The project inventory does not record an assigned version.</dd></div>
        </dl>
      </DialogContent>
    </Dialog>
  )
}

function skillErrorTitle(error: unknown) {
  if (error instanceof PdoApiError) {
    if (error.status === 401) return 'Sign in to view project skills'
    if (error.status === 403) return 'Access to project skills was denied'
    if (error.status === 404) return 'Project skills are unavailable for this account'
  }
  return 'Could not load project skills'
}

export function ProjectSkillHub({ items, loading, error, retry, ...scope }: ProjectScope & {
  items: ProjectCustomizationItem[]
  loading: boolean
  error: unknown
  retry: () => void
}) {
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('all')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const skills = useMemo(() => projectSkills(items), [items])
  const categories = useMemo(() => Array.from(
    new Map(skills.map((skill) => [skill.category.id, skill.category])).values(),
  ).sort((a, b) => a.label.localeCompare(b.label)), [skills])
  const activeCategory = categories.some((group) => group.id === category) ? category : 'all'
  const visible = filterProjectSkills(skills, activeCategory, search)
  const selected = skills.find(({ item }) => item.id === selectedId)
  const ready = !loading && !error
  return (
    <section aria-label="Project Skill Hub" className="@container/skills flex h-full min-h-0 min-w-0 flex-col">
      <header className="flex shrink-0 flex-wrap items-center gap-3 border-b px-4 py-3">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <h2 className="whitespace-nowrap text-sm font-semibold">Skill Hub</h2>
          {ready && <Badge aria-live="polite" aria-label={`${visible.length} of ${skills.length} skills`}
            className="font-normal tabular-nums" variant="outline">
            {visible.length === skills.length ? skills.length : `${visible.length} / ${skills.length}`}
          </Badge>}
        </div>
        {ready && skills.length > 0 && <div className="relative w-full @md/skills:w-56">
          <Search aria-hidden="true" className="pointer-events-none absolute top-2 left-2.5 size-4 text-muted-foreground" />
          <Input aria-label="Search skills" className="h-8 pl-8" onChange={(e) => setSearch(e.currentTarget.value)}
            placeholder="Search skills…" type="search" value={search} />
        </div>}
      </header>
      {ready && skills.length > 0 && <div className="shrink-0 overflow-x-auto border-b px-3 py-2">
        <ToggleGroup aria-label="Skill categories" className="w-max gap-1 bg-transparent p-0 ring-0"
          onValueChange={(value) => { if (typeof value === 'string' && value) setCategory(value) }}
          size="sm" type="single" value={activeCategory}>
          <ToggleGroupItem className="shrink-0 gap-1.5" value="all"><LayoutGrid aria-hidden="true" />All</ToggleGroupItem>
          {categories.map((group) => {
            const Icon = group.id === 'declarations' ? Bot : Folder
            return <ToggleGroupItem className="shrink-0 gap-1.5" key={group.id} value={group.id}>
              <Icon aria-hidden="true" />{group.label}
            </ToggleGroupItem>
          })}
        </ToggleGroup>
      </div>}
      <ScrollArea className="min-h-0 flex-1" viewportClassName="px-4 py-4">
        {error ? <Alert variant="destructive">
          <AlertTitle>{skillErrorTitle(error)}</AlertTitle>
          <AlertDescription>{errorMessage(error)}
            <Button className="mt-2 w-fit" onClick={retry} size="sm" variant="outline">Try again</Button>
          </AlertDescription>
        </Alert> : loading ? <p className="text-sm text-muted-foreground" role="status">Loading project skills…</p>
          : skills.length === 0 ? <p className="py-8 text-center text-sm text-muted-foreground">This project has no skills yet.</p>
          : !visible.length ? <div className="grid justify-items-center gap-3 py-8 text-sm">
            <p role="status">No skills match these filters.</p>
            <Button onClick={() => { setSearch(''); setCategory('all') }} size="sm" variant="outline">Clear filters</Button>
          </div> : <ul aria-label="Skills" className="grid grid-cols-1 gap-3 @xl/skills:grid-cols-2 @4xl/skills:grid-cols-3 @7xl/skills:grid-cols-4">
            {visible.map((skill) => {
              const { item, title } = skill
              const declared = item.origin === 'agent-declaration'
              const Icon = declared ? Bot : Package
              return <li className="min-w-0" key={item.id}>
                <button aria-haspopup="dialog" className="group h-full w-full rounded-xl text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  onClick={() => setSelectedId(item.id)} type="button">
                  <Card className="h-full gap-3 py-4 shadow-none transition-colors group-hover:bg-muted/50">
                    <CardHeader className="flex min-w-0 items-start gap-3 px-4">
                      <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-muted text-muted-foreground">
                        <Icon aria-hidden="true" className="size-[18px]" />
                      </span>
                      <div className="min-w-0">
                        <CardTitle className="break-words text-sm">{title}</CardTitle>
                        <CardDescription className="mt-1 line-clamp-2 break-all text-xs leading-relaxed">
                          {item.relative_path ? `.pdo/${item.relative_path}` : item.description}
                        </CardDescription>
                      </div>
                    </CardHeader>
                    <CardContent className="mt-auto px-4 text-xs text-muted-foreground">
                      {declared ? 'Agent declaration' : 'Project file'}
                    </CardContent>
                  </Card>
                </button>
              </li>
            })}
          </ul>}
      </ScrollArea>
      {ready && selected && <SkillDetail close={() => setSelectedId(null)} scope={scope} skill={selected} />}
    </section>
  )
}
