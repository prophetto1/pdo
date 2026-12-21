import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Building2, Folder, Search } from 'lucide-react'

import { HarnessGrid } from '@/components/agents/add-agent/marketplace/harness-catalog'
import { RuntimeModelField } from '@/components/agents/add-agent/RuntimeModelField'
import { useAuth } from '@/components/auth/AuthProvider'
import { AiConfigurationPageHeader } from '@/components/organization-settings/AiConfigurationPageHeader'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import type { AiSettingsProject } from '@/hooks/use-ai-settings-project'
import {
  harnessCatalogKey, saveRuntimeSetup, setHarnessChoice, useHarnessCatalog, type HarnessChoice, type RuntimeSetupSave,
} from '@/lib/harness-catalog-api'
import { PdoApiError } from '@/lib/pdo-api'
import { listProjects } from '@/lib/projects-client'
import { QUERY_KEYS } from '@/lib/query-policy'

type Props = {
  project: AiSettingsProject
  retryProject: () => void
  startAtOrganization?: boolean
  organizationPublicId: string
}

export function HarnessSettings({ organizationPublicId, project, retryProject, startAtOrganization = false }: Props) {
  const { account } = useAuth()
  const current = project.state === 'ready' ? project.publicId : undefined
  // A membership or account change must never retain the previous project's actions.
  return (
    <section className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden" data-testid="harness-settings">
      {project.state === 'pending' ? <p className="p-5" role="status">Loading project…</p>
        : project.state === 'denied' || project.state === 'unavailable' ? (
          <Alert role="alert">
            <AlertTitle>Project unavailable</AlertTitle>
            <AlertDescription>Check your project access and try again.</AlertDescription>
            <Button size="sm" variant="outline" onClick={retryProject}>Try again</Button>
          </Alert>
        ) : <CatalogScope key={JSON.stringify([account?.user.id, organizationPublicId, current])}
          organization={organizationPublicId} current={current} startAtOrganization={startAtOrganization}
          currentName={project.state === 'ready' ? project.name : undefined} />}
    </section>
  )
}

function CatalogScope({ organization, current, currentName, startAtOrganization }: {
  startAtOrganization: boolean
  organization: string
  current?: string
  currentName?: string
}) {
  const { account } = useAuth()
  const [project, setProject] = useState(startAtOrganization ? undefined : current)
  const projects = useQuery({
    queryKey: [...QUERY_KEYS.organization.projects(organization), 'harness-membership', account?.user.id],
    queryFn: () => listProjects(organization),
    enabled: !current && Boolean(account?.user.id),
    retry: false,
  })
  const choices = current ? [{ project_id: current, name: currentName }]
    : (projects.data?.items ?? []).filter(row => row.membership_role)
  const name = choices.find(row => row.project_id === project)?.name
  return <>
    <AiConfigurationPageHeader title="Providers & harnesses"
      description={project ? 'Choose which shared setups this project uses.' : 'Share a setup once. Each project chooses whether to use it.'}
      trailing={<div className="flex min-w-0 flex-wrap items-center gap-1" role="group" aria-label="Catalog scope">
        <Button type="button" size="sm" variant={project ? 'ghost' : 'secondary'}
          aria-pressed={!project} onClick={() => setProject(undefined)}>
          <Building2 aria-hidden="true" /> Organization
        </Button>
        {current ? <Button type="button" size="sm" variant={project ? 'secondary' : 'ghost'}
          className="max-w-52" aria-pressed={Boolean(project)} onClick={() => setProject(current)}>
          <Folder aria-hidden="true" /><span className="truncate">{currentName}</span>
        </Button> : <Select value={project ?? null} onValueChange={setProject}>
          <SelectTrigger size="sm" aria-label="Choose a project" className="max-w-52">
            <Folder aria-hidden="true" /><SelectValue placeholder="Choose a project">{name}</SelectValue>
          </SelectTrigger>
          <SelectContent>
            {choices.map(row => <SelectItem key={row.project_id} value={row.project_id}>{row.name}</SelectItem>)}
            {!choices.length && <p role="status" className="p-2 text-sm">
              {projects.isError ? 'Could not load projects.' : projects.isPending ? 'Loading projects…' : 'No projects yet.'}
            </p>}
          </SelectContent>
        </Select>}
      </div>} />
    {!current && projects.isError && <Button variant="ghost" onClick={() => void projects.refetch()}>Reload project list</Button>}
    <Choices key={project ?? 'organization'} organization={organization} project={project} />
  </>
}

function Choices({ organization, project }: { organization: string; project?: string }) {
  const { account } = useAuth()
  const [search, setSearch] = useState('')
  const [configure, setConfigure] = useState<HarnessChoice>()
  const queryClient = useQueryClient()
  const catalog = useHarnessCatalog(organization, project)
  const update = useMutation({
    mutationFn: ({ item, operation }: { item: HarnessChoice; operation: string }) =>
      setHarnessChoice(organization, project, item, operation),
    retry: false,
    onSettled: () => queryClient.invalidateQueries({ queryKey: harnessCatalogKey(organization, account?.user.id) }),
  })
  if (catalog.isError) return <Alert role="alert">
    <AlertTitle>Could not load the catalog</AlertTitle>
    <AlertDescription>Check your access or try again.</AlertDescription>
    <Button type="button" variant="outline" size="sm" onClick={() => void catalog.refetch()}>Try again</Button>
  </Alert>
  if (!catalog.data) return <p className="p-5" role="status">Loading harnesses…</p>

  const { items, can_manage: canManage } = catalog.data
  const query = search.trim().toLowerCase()
  const rows = query ? items.filter(item =>
    [item.title, item.harness_id, item.provider_label, item.description].some(value => value.toLowerCase().includes(query)),
  ) : items
  const count = items.filter(row => row.enabled).length
  const setupChoice = configure && items.find(item =>
    item.harness_id === configure.harness_id && item.provider_key === configure.provider_key)
  return (
    <ScrollArea className="min-h-0 flex-1">
      <div className="mx-auto grid w-full min-w-0 max-w-[1168px] gap-4 p-4 sm:px-6 sm:py-5">
        <div className="flex min-w-0 flex-wrap items-center justify-between gap-3">
          <div>
            <p className="text-sm font-medium" role="status">
              {count} {count === 1 ? 'setup' : 'setups'} {project ? 'in this project' : 'shared with projects'}
            </p>
            <p className="mt-1 text-sm text-muted-foreground">
              {canManage ? 'Accounts and devices can be connected later.' : 'You have read-only access.'}
            </p>
          </div>
          <label className="relative min-w-0 max-w-full flex-1 basis-52 sm:max-w-72">
            <Search aria-hidden="true" className="absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input type="search" className="pl-9" placeholder="Search providers or harnesses"
              aria-label="Search providers or harnesses" value={search} onChange={event => setSearch(event.target.value)} />
          </label>
        </div>
        {update.isError && <Alert variant="destructive" role="alert">
          <AlertTitle>{update.error instanceof PdoApiError && update.error.status === 409
            ? 'The catalog changed. Review the latest choices.' : 'Could not confirm the change. Check the latest choices.'}</AlertTitle>
          <Button size="sm" variant="outline" onClick={() => { update.reset(); void catalog.refetch() }}>Refresh</Button>
        </Alert>}
        {rows.length > 0 ? <HarnessGrid rows={rows} project={Boolean(project)}
          canManage={canManage} saving={update.isPending ? update.variables.item : undefined}
          onConfigure={project ? undefined : setConfigure}
          onChange={item => {
            if (!project && !item.enabled) setConfigure(item)
            else update.mutate({ item, operation: crypto.randomUUID() })
          }} />
          : <div role="status" className="rounded-xl border border-dashed px-4 py-12 text-center text-sm">
            {items.length ? <>
              <p>No matching providers or harnesses.</p>
              <Button variant="link" onClick={() => setSearch('')}>Clear search</Button>
            </> : <p>No setups are shared yet. Open Organization to see the available harnesses.</p>}
          </div>}
        {setupChoice && canManage && <OrganizationSetupDialog organization={organization}
          choice={setupChoice} onClose={() => setConfigure(undefined)}
          refresh={() => queryClient.invalidateQueries({ queryKey: harnessCatalogKey(organization, account?.user.id) })} />}
      </div>
    </ScrollArea>
  )
}

function OrganizationSetupDialog({ organization, choice, onClose, refresh }: {
  organization: string
  choice: HarnessChoice
  onClose: () => void
  refresh: () => Promise<unknown>
}) {
  const [model, setModel] = useState(choice.setup?.model_id ?? null)
  const attempt = useRef<RuntimeSetupSave>(undefined)
  const update = useMutation({
    retry: false,
    mutationFn: (body: RuntimeSetupSave) => saveRuntimeSetup(organization, undefined, choice, body),
    onSuccess: async () => { await refresh(); onClose() },
    onError: async error => {
      if (error instanceof PdoApiError && error.status < 500 && error.status !== 408) attempt.current = undefined
      if (error instanceof PdoApiError && error.status === 409) await refresh()
    },
  })
  return <Dialog open onOpenChange={open => { if (!open && !update.isPending) onClose() }}>
    <DialogContent showCloseButton={!update.isPending}>
      <DialogHeader>
        <DialogTitle>{choice.title} setup</DialogTitle>
        <DialogDescription>{choice.provider_label} · Available to projects in this organization after you save.</DialogDescription>
      </DialogHeader>
      <fieldset disabled={update.isPending}>
        <RuntimeModelField organization={organization} provider={choice.provider_key} value={model} onChange={value => {
          attempt.current = undefined
          update.reset()
          setModel(value)
        }} />
      </fieldset>
      {update.isError && <p role="alert" className="text-sm text-destructive">
        {update.error instanceof PdoApiError ? update.error.message : 'Could not confirm this setup. Please retry.'}
      </p>}
      <DialogFooter>
        <Button variant="outline" disabled={update.isPending} onClick={onClose}>Cancel</Button>
        <Button disabled={update.isPending} onClick={() => {
          attempt.current ??= {
            operation_id: crypto.randomUUID(), expected_offer_version: choice.version, configuration: { model_id: model },
          }
          update.mutate(attempt.current)
        }}>{update.isPending ? 'Saving…' : 'Save'}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}
