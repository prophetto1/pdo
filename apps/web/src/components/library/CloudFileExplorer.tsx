import { useQuery } from '@tanstack/react-query'
import { ChevronRight, Cloud, File, FileJson, Folder, Info, Link2, LockKeyhole, RefreshCw } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { savedAgentModel, useAgentBuild, useAgentRoster, type AgentSummary } from '@/lib/agent-builds-api'
import { cn } from '@/lib/cn'
import { useHarnessCatalog, type HarnessChoice } from '@/lib/harness-catalog-api'
import { listLibraryAssets, type LibraryAsset } from '@/lib/library-api'
import type { LibraryScope } from '@/lib/library-route-state'
import { listProjects, projectLocationLabel, type Project } from '@/lib/projects-client'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import { canonicalProjectPublicId } from '@/lib/route-segments'
import { getFileKind } from './project-files/file-types'
import { loadStrategyFor } from './project-files/preview-load'
import { TextStage } from './project-files/preview-stages'
import { usePreviewContent } from './project-files/use-preview-content'

type ScopeProps = { scope: LibraryScope; userId: string }

function Notice({ children }: { children: ReactNode }) {
  return <p className="p-5 text-sm text-muted-foreground" role="status">{children}</p>
}

// Resolve the project before mounting either reader. A cloud project may also have
// a working folder. Only the working-folder surface should call the local runtime.
export function FileExplorerBoundary({ scope, userId, children, changes, onExitChanges }: ScopeProps & {
  children: ReactNode
  changes: boolean
  onExitChanges: () => void
}) {
  const [folder, setFolder] = useState(changes)
  const projects = useQuery({
    queryKey: QUERY_KEYS.organization.projects(scope.organizationPublicId),
    queryFn: () => listProjects(scope.organizationPublicId),
    ...QUERY_POLICY.default,
    refetchOnMount: 'always',
  })
  if (projects.isPending || (!projects.isFetchedAfterMount && projects.isFetching)) {
    return <Notice>Opening File Explorer…</Notice>
  }
  const project = projects.data?.items.find(item =>
    canonicalProjectPublicId(item.project_id) === canonicalProjectPublicId(scope.projectPublicId))
  if (projects.isError || !project || !project.membership_role || project.archived_at || project.status !== 'active') {
    return <Notice>Project unavailable. <button className="underline" onClick={() => void projects.refetch()}>Retry</button></Notice>
  }
  if (project.working_location !== 'cloud') return children
  const attached = projectLocationLabel(project) === 'Both'
  if (project.membership_role !== 'owner') {
    return attached ? children : <Notice>Only the project owner can open Project configuration.</Notice>
  }

  const local = attached && (folder || changes)
  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col">
      {attached && (
        <div className="flex shrink-0 gap-1 border-b border-border p-1 text-xs">
          <button type="button" aria-pressed={!local} className="rounded px-3 py-2 aria-pressed:bg-muted"
            onClick={() => { setFolder(false); if (changes) onExitChanges() }}>Cloud storage</button>
          <button type="button" aria-pressed={local} className="rounded px-3 py-2 aria-pressed:bg-muted"
            onClick={() => setFolder(true)}>Working folder</button>
        </div>
      )}
      <div className="min-h-0 flex-1">
        {local ? children : (
          <CloudFileExplorer scope={scope} userId={userId} project={project}
            refreshProject={() => void projects.refetch()} />
        )}
      </div>
    </div>
  )
}

function Branch({ label, children, linked = false }: { label: string; children: ReactNode; linked?: boolean }) {
  const Icon = linked ? Link2 : Folder
  return (
    <details open className="group/branch my-1">
      <summary className="flex cursor-pointer list-none items-center gap-2 rounded px-1.5 py-2 text-[13px] font-medium hover:bg-muted">
        <ChevronRight aria-hidden className="size-3.5 text-muted-foreground group-open/branch:rotate-90" />
        <Icon aria-hidden className="size-4 text-muted-foreground" />
        {label}
      </summary>
      <div className="ml-3 border-l border-border pl-2">{children}</div>
    </details>
  )
}

function Details({ rows }: { rows: [string, string][] }) {
  return (
    <dl className="max-w-2xl divide-y divide-border px-5 py-2 text-sm">
      {rows.map(([label, value]) => (
        <div key={label} className="grid grid-cols-[minmax(6rem,30%)_1fr] gap-3 py-3">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="min-w-0 break-words [overflow-wrap:anywhere]">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

function AgentPreview({ scope, agent }: { scope: LibraryScope; agent: AgentSummary }) {
  const result = useAgentBuild(scope, agent.agent_id)
  const build = result.data
  if (result.isFetching) return <Notice>Opening agent.json…</Notice>
  if (result.isError || !build) return <Notice>This definition could not be opened. Refresh cloud storage to retry.</Notice>
  if (build.organization_public_id !== scope.organizationPublicId || build.project_public_id !== scope.projectPublicId ||
    build.agent_id !== agent.agent_id || build.revision_id !== agent.revision_id) {
    return <Notice>The definition does not match this project and revision. Refresh cloud storage.</Notice>
  }
  return (
    <>
      <div className="border-b border-border px-5 py-3 text-xs text-muted-foreground">
        <p className="mb-1 break-words font-medium text-foreground">
          {build.harness_id} · {savedAgentModel(build)} · {build.role}
        </p>
        {/* Earlier definitions may be under a legacy prefix. Only v2 guarantees this relative path. */}
        <code className="break-all">{build.schema_version === 2
          ? 'agents/' + build.agent_id + '/revisions/' + build.revision_id + '/agent.json'
          : 'Revision ' + build.revision_id}</code>
      </div>
      <pre className="whitespace-pre-wrap p-5 font-mono text-xs leading-5 [overflow-wrap:anywhere]">{JSON.stringify(build, null, 2)}</pre>
    </>
  )
}

function FileContent({ scope, asset }: { scope: LibraryScope; asset: LibraryAsset }) {
  const kind = getFileKind(asset.mime_type, asset.filename)
  const strategy = loadStrategyFor(kind, asset.mime_type, asset.filename)
  const preview = usePreviewContent(scope, asset, kind, strategy)
  if (strategy === 'none') {
    return (
      <>
        <Details rows={[['Type', asset.mime_type], ['Size', asset.byte_size.toLocaleString() + ' bytes']]} />
        <Notice>Inline preview is unavailable for this file type.</Notice>
      </>
    )
  }
  if (preview.error) return <Notice>This file could not be previewed. Open it from Project Files for more options.</Notice>
  if (preview.content !== null) return <TextStage content={preview.content} />
  if (!preview.blobUrl) return <Notice>Opening file…</Notice>
  return kind === 'pdf'
    ? <iframe title={asset.filename} src={preview.blobUrl} className="h-full w-full border-0" />
    : <img className="mx-auto max-h-full max-w-full object-contain p-4" src={preview.blobUrl} alt={asset.filename} />
}

function SetupDetails({ item }: { item: HarnessChoice }) {
  if (!item.setup) return null
  return (
    <>
      <Details rows={[
        ['Harness', item.title], ['Provider', item.provider_label], ['Model', item.setup.model_id ?? 'Harness default'],
        ['Setup ID', item.setup.id], ['Version', String(item.offer_version)],
      ]} />
      <Notice>This setup belongs to the organization. A saved agent keeps the setup recorded in its own revision.</Notice>
    </>
  )
}

function CloudFileExplorer({ scope, userId, project, refreshProject }: ScopeProps & {
  project: Project
  refreshProject: () => void
}) {
  const [selected, setSelected] = useState('project')
  const [generation, setGeneration] = useState(0)
  const { organizationPublicId: org, projectPublicId: id } = scope
  const roster = useAgentRoster(scope)
  const catalog = useHarnessCatalog(org, id)
  const files = useQuery({
    queryKey: ['library', 'assets', org, id, 'all', 'cloud-explorer', userId],
    queryFn: () => listLibraryAssets(org, id, { category: 'all' }),
    ...QUERY_POLICY.default,
    refetchOnMount: 'always',
    retry: false,
    gcTime: 0,
  })

  const agents = roster.isError ? [] : roster.data?.items ?? []
  const setups = catalog.isError || catalog.data?.scope !== 'project' ? []
    : catalog.data.items.filter(item => item.enabled && item.setup)
  const assets = files.isError ? [] : (files.data?.items ?? []).filter(item =>
    item.organization_public_id === org && item.project_id === id && item.status === 'ready')
  const agent = agents.find(row => selected === 'agent:' + row.agent_id)
  const setup = setups.find(row => selected === 'setup:' + row.setup?.id)
  const file = assets.find(row => selected === 'file:' + row.id)
  const title = agent ? (agent.label || agent.name) + ' / agent.json'
    : setup ? setup.title : file ? file.filename : selected === 'project' ? project.name : 'Selection unavailable'
  const source = agent ? 'Saved agent definition' : setup ? 'Organization setup · Project catalog'
    : file ? 'Project Files' : selected === 'project' ? 'Project record' : 'Cloud storage'
  const busy = roster.isFetching || catalog.isFetching || files.isFetching

  function refresh() {
    refreshProject()
    setGeneration(value => value + 1)
    void roster.refetch()
    void catalog.refetch()
    void files.refetch()
  }

  function row(key: string, label: string, Icon: typeof File) {
    return (
      <button type="button" key={key} aria-current={key === selected ? 'true' : undefined} title={label}
        className={cn('flex w-full items-center gap-2 rounded-md px-2 py-2 text-left text-[13px] hover:bg-muted',
          key === selected && 'bg-foreground/10 font-medium text-foreground hover:bg-foreground/10')}
        onClick={() => setSelected(key)}>
        <Icon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        <span className="truncate">{label}</span>
      </button>
    )
  }

  function empty(result: { isError: boolean; isFetching: boolean }, message: string) {
    return <p className="px-2 py-2 text-xs text-muted-foreground">{result.isError
      ? 'Could not load. Try Refresh.' : result.isFetching ? 'Loading…' : message}</p>
  }

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col bg-background text-foreground md:flex-row">
      <nav aria-label="Cloud storage" className="flex max-h-[38%] min-h-0 shrink-0 flex-col border-b border-border bg-muted/10 md:max-h-none md:w-72 md:border-r md:border-b-0">
        <div className="flex h-14 shrink-0 items-center gap-2 border-b border-border px-4">
          <Cloud aria-hidden className="size-4" />
          <h2 className="flex-1 text-sm font-medium">Cloud storage</h2>
          <button type="button" aria-label="Refresh cloud storage" title="Refresh cloud storage"
            className="rounded p-2 text-muted-foreground hover:bg-muted" disabled={busy} onClick={refresh}>
            <RefreshCw aria-hidden className={cn('size-3.5', busy && 'motion-safe:animate-spin')} />
          </button>
        </div>
        <div className="min-h-0 overflow-auto p-2">
          <Branch label="Project configuration">
            {row('project', 'Project details', Info)}
            <div className="mt-2 px-2 text-xs text-muted-foreground">Agents</div>
            {agents.length ? agents.map(item => row('agent:' + item.agent_id, (item.label || item.name) + ' / agent.json', FileJson))
              : empty(roster, 'No saved agents')}
          </Branch>
          <Branch label="Project Files">
            {assets.length ? assets.map(item => row('file:' + item.id, item.filename, File)) : empty(files, 'No project files')}
          </Branch>
          <div className="mt-3 border-t border-border pt-2">
            <Branch label="Linked organization setups" linked>
              {setups.length ? setups.map(item => row('setup:' + item.setup?.id, item.title, Link2)) : empty(catalog, 'No linked setups')}
            </Branch>
          </div>
        </div>
      </nav>
      <section aria-label="Cloud preview" className="flex min-h-0 min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center gap-3 border-b border-border px-5">
          <div className="min-w-0 flex-1">
            <h3 title={title} className="truncate text-sm font-medium">{title}</h3>
            <p className="truncate text-xs text-muted-foreground">{source}</p>
          </div>
          <span className="flex items-center gap-1.5 text-xs text-muted-foreground"><LockKeyhole className="size-3" /> Read only</span>
        </header>
        <div key={selected + ':' + generation} className="min-h-0 flex-1 overflow-auto">
          {agent ? <AgentPreview key={agent.revision_id} scope={scope} agent={agent} />
            : setup ? <SetupDetails item={setup} />
              : file ? <FileContent scope={scope} asset={file} />
                : selected === 'project' ? (
                  <>
                    <Details rows={[
                      ['Organization ID', org], ['Project ID', id], ['Storage', 'Cloud'],
                      ['Description', project.description || '—'], ['Goals', project.goals || '—'],
                    ]} />
                    <Notice>Select an agent to see its saved definition, or open a project file to preview its contents.</Notice>
                  </>
                ) : <Notice>Select an item in Cloud storage.</Notice>}
        </div>
      </section>
    </div>
  )
}
