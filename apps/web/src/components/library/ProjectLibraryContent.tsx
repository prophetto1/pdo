'use client'

import {
  useEffect,
  useMemo,
  useState,
} from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  IconArchive,
  IconBox,
  IconCode,
  IconDatabase,
  IconDotsVertical,
  IconDownload,
  IconFileDescription,
  IconLayoutGrid,
  IconListDetails,
  IconPhoto,
  IconSearch,
  IconTable,
  IconUpload,
  IconX,
} from '@tabler/icons-react'

import { PageSection } from '@/components/layout/PageLayout'
import { LibraryFileUploader } from '@/components/library/LibraryFileUploader'
import { FilePreview } from '@/components/library/project-files/file-preview'
import { FilePreviewActions } from '@/components/library/project-files/file-preview-actions'
import { basename } from '@/components/library/project-files/file-paths'
import { getFileIcon } from '@/components/library/project-files/file-icons'
import { DockWorkspace } from '@/components/workbench/DockWorkspace'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useBreakpoint } from '@/hooks/use-breakpoint'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from '@/components/ui/input-group'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import type { LibraryScope, LibraryRouteState } from '@/lib/library-route-state'
import { cn } from '@/lib/cn'
import { typographyStyle } from '@/lib/design-system'
import {
  createLibraryAssetDownloadUrl,
  getLibraryUploadConfig,
  listLibraryAssets,
  type LibraryAsset,
  type LibraryUploadConfig,
} from '@/lib/library-api'
import { notify } from '@/lib/notify'
import { listProjects, type Project } from '@/lib/projects-client'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'

type LibraryCategory = 'files' | 'artifacts' | 'all'
type AssetTypeFilter = 'all' | 'documents' | 'images' | 'code' | 'archives' | 'data' | 'other'
type SortMode = 'newest' | 'oldest' | 'name' | 'size'
type ViewMode = 'cards' | 'table'

const CATEGORY_OPTIONS: Array<{ label: string; value: LibraryCategory }> = [
  { label: 'Files', value: 'files' },
  { label: 'Chat Artifacts', value: 'artifacts' },
  { label: 'All', value: 'all' },
]

const TYPE_FILTERS: Array<{ label: string; value: AssetTypeFilter }> = [
  { label: 'All types', value: 'all' },
  { label: 'Documents', value: 'documents' },
  { label: 'Images', value: 'images' },
  { label: 'Code', value: 'code' },
  { label: 'Archives', value: 'archives' },
  { label: 'Data', value: 'data' },
  { label: 'Other', value: 'other' },
]

const SORT_OPTIONS: Array<{ label: string; value: SortMode }> = [
  { label: 'Newest', value: 'newest' },
  { label: 'Oldest', value: 'oldest' },
  { label: 'Name', value: 'name' },
  { label: 'Size', value: 'size' },
]

/** Document tabs are keyed by the project-scoped asset ID. */
function projectDocumentKey(projectPublicId: string, assetId: string) {
  return `${projectPublicId}:${assetId}`
}

const dockTabListClassName = cn(
  'h-7 w-fit min-w-0 flex-1 shrink-0 items-center justify-start gap-0.5 rounded-none bg-transparent p-0',
  'max-w-full overflow-x-auto overflow-y-hidden text-muted-foreground shadow-none',
)

const dockTabTriggerClassName = cn(
  'inline-flex h-auto min-h-0 flex-none shrink-0 grow-0 items-center justify-center gap-0',
  'rounded-md border border-transparent bg-transparent p-[5px]',
  'text-center text-[11px] font-medium leading-none whitespace-nowrap text-muted-foreground shadow-none after:hidden',
  'hover:text-foreground',
  'data-active:border-primary/30 data-active:bg-primary/12 data-active:text-foreground data-active:shadow-none',
  'dark:data-active:border-primary/30 dark:data-active:bg-primary/12 dark:data-active:text-foreground',
)

const CODE_EXTENSIONS = new Set([
  'c',
  'css',
  'go',
  'html',
  'js',
  'json',
  'jsx',
  'md',
  'mdx',
  'py',
  'rb',
  'rs',
  'sql',
  'tsx',
  'ts',
  'xml',
  'yaml',
  'yml',
])

const ARCHIVE_EXTENSIONS = new Set(['7z', 'gz', 'rar', 'tar', 'tgz', 'zip'])
const DATA_EXTENSIONS = new Set(['csv', 'db', 'jsonl', 'parquet', 'tsv', 'xlsx'])

function formatBytes(value: number) {
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`
  return `${(value / (1024 * 1024 * 1024)).toFixed(1)} GB`
}

function formatDate(value: string | null) {
  if (!value) return 'Draft'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return 'Draft'
  return new Intl.DateTimeFormat(undefined, {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  }).format(date)
}

function formatSourceType(value: string | null | undefined) {
  const source = value?.trim() || 'manual'
  return source
    .replace(/[_-]/g, ' ')
    .replace(/\b\w/g, (letter) => letter.toUpperCase())
}

function getFileExtension(filename: string) {
  const parts = filename.toLowerCase().split('.')
  if (parts.length < 2) return 'file'
  return parts.at(-1) || 'file'
}

function getAssetType(asset: LibraryAsset): AssetTypeFilter {
  const mime = asset.mime_type.toLowerCase()
  const extension = getFileExtension(asset.filename)

  if (mime.startsWith('image/')) return 'images'
  if (mime.includes('zip') || mime.includes('tar') || ARCHIVE_EXTENSIONS.has(extension)) {
    return 'archives'
  }
  if (
    mime.includes('json') ||
    mime.includes('spreadsheet') ||
    mime.includes('csv') ||
    DATA_EXTENSIONS.has(extension)
  ) {
    return 'data'
  }
  if (
    mime.startsWith('text/') ||
    mime.includes('javascript') ||
    mime.includes('typescript') ||
    CODE_EXTENSIONS.has(extension)
  ) {
    return 'code'
  }
  if (
    mime.includes('pdf') ||
    mime.includes('document') ||
    mime.includes('presentation') ||
    mime.includes('markdown')
  ) {
    return 'documents'
  }

  return 'other'
}

function getAssetTypeLabel(asset: LibraryAsset) {
  const type = getAssetType(asset)
  const match = TYPE_FILTERS.find((option) => option.value === type)
  return match?.label ?? 'Other'
}

function getAssetTypeIcon(asset: LibraryAsset) {
  switch (getAssetType(asset)) {
    case 'archives':
      return IconArchive
    case 'code':
      return IconCode
    case 'data':
      return IconDatabase
    case 'documents':
      return IconFileDescription
    case 'images':
      return IconPhoto
    default:
      return IconBox
  }
}

function getAssetTimestamp(asset: LibraryAsset) {
  const date = new Date(asset.created_at ?? asset.updated_at ?? '')
  return Number.isNaN(date.getTime()) ? 0 : date.getTime()
}

function sortAssets(assets: LibraryAsset[], sortMode: SortMode) {
  return [...assets].sort((left, right) => {
    if (sortMode === 'name') return left.filename.localeCompare(right.filename)
    if (sortMode === 'size') return right.byte_size - left.byte_size
    if (sortMode === 'oldest') return getAssetTimestamp(left) - getAssetTimestamp(right)
    return getAssetTimestamp(right) - getAssetTimestamp(left)
  })
}

function getProjectName(
  asset: LibraryAsset,
  projectById: Map<string, Project>,
  projectsUnavailable: boolean,
) {
  const project = projectById.get(asset.project_id)
  if (project) return project.name
  return projectsUnavailable ? 'Project unavailable' : 'Project loading'
}

function assetMatchesSearch(asset: LibraryAsset, search: string) {
  const needle = search.trim().toLowerCase()
  if (!needle) return true
  return [
    asset.filename,
    asset.mime_type,
    asset.source_type,
    asset.source_artifact_id,
    asset.source_chat_session_hash,
    asset.source_chat_session_title,
  ]
    .filter(Boolean)
    .some((value) => String(value).toLowerCase().includes(needle))
}

export type ProjectLibraryContentProps = {
  scope: LibraryScope
  state: LibraryRouteState
  onStateChange: (next: LibraryRouteState) => void
}

export function ProjectLibraryContent({ scope, state, onStateChange }: ProjectLibraryContentProps) {
  const queryClient = useQueryClient()
  const { organizationPublicId: organizationId, projectPublicId: projectId } = scope
  const { category, view: viewMode } = state

  const [search, setSearch] = useState('')
  const [sortMode, setSortMode] = useState<SortMode>('newest')
  const [typeFilter, setTypeFilter] = useState<AssetTypeFilter>('all')
  const [detailsAsset, setDetailsAsset] = useState<LibraryAsset | null>(null)
  const [openDocuments, setOpenDocuments] = useState<LibraryAsset[]>([])
  const [activeDocumentKey, setActiveDocumentKey] = useState<string | null>(null)
  const [uploaderOpen, setUploaderOpen] = useState(false)
  const isDesktop = useBreakpoint('lg')

  useEffect(() => {
    if (!state.uploadRequested) return
    setUploaderOpen(true)
    onStateChange({ ...state, uploadRequested: false })
  }, [state, onStateChange])

  const projectsQuery = useQuery({
    queryKey: QUERY_KEYS.organization.projects(organizationId),
    queryFn: () => listProjects(organizationId),
    ...QUERY_POLICY.live,
  })

  const assetsQuery = useQuery({
    queryKey: ['library', 'assets', organizationId, projectId, category],
    queryFn: () => listLibraryAssets(organizationId, projectId, { category }),
    ...QUERY_POLICY.live,
  })

  const uploadConfigQuery = useQuery({
    queryKey: ['library', 'uploads', 'config', organizationId, projectId],
    queryFn: () => getLibraryUploadConfig(organizationId, projectId),
    ...QUERY_POLICY.live,
  })

  const projects = projectsQuery.data?.items ?? []
  const assets = assetsQuery.data?.items ?? []
  const projectById = useMemo(
    () => new Map(projects.map((project) => [project.project_id, project])),
    [projects],
  )
  const projectsUnavailable = projectsQuery.isError
  const selectedProject = projectById.get(projectId)
  const contextState = projectsQuery.isError ? 'unavailable'
    : projectsQuery.isPending ? 'loading'
      : selectedProject?.name.trim() ? 'ready' : 'missing'
  const projectLabel = contextState === 'ready' ? selectedProject!.name
    : contextState === 'loading' ? 'Loading project name'
      : contextState === 'missing' ? 'Project name not found' : 'Project name unavailable'

  const filteredAssets = useMemo(() => {
    const matching = assets.filter((asset) => {
      if (typeFilter !== 'all' && getAssetType(asset) !== typeFilter) return false
      return assetMatchesSearch(asset, search)
    })
    return sortAssets(matching, sortMode)
  }, [assets, search, sortMode, typeFilter])

  function setRouteFilter(nextValues: {
    category?: LibraryCategory
    view?: ViewMode
  }) {
    onStateChange({ ...state, ...nextValues, uploadRequested: false })
  }

  async function handleDownload(asset: LibraryAsset) {
    try {
      const download = await createLibraryAssetDownloadUrl(
        organizationId,
        projectId,
        asset.id,
      )
      const anchor = document.createElement('a')
      anchor.href = download.download_url
      anchor.download = download.filename
      anchor.rel = 'noreferrer'
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
    } catch (error) {
      notify.error(error instanceof Error ? error.message : 'Download failed.')
    }
  }

  function openUploader() {
    setUploaderOpen(true)
  }

  function openDocument(asset: LibraryAsset) {
    const key = projectDocumentKey(projectId, asset.id)
    setOpenDocuments((current) => {
      if (current.some((candidate) => candidate.id === asset.id)) {
        return current.map((candidate) => (candidate.id === asset.id ? asset : candidate))
      }
      return [...current, asset]
    })
    setActiveDocumentKey(key)
  }

  function closeDocument(assetId: string) {
    const closingKey = projectDocumentKey(projectId, assetId)
    const index = openDocuments.findIndex((asset) => asset.id === assetId)
    if (index === -1) return
    const remaining = openDocuments.filter((asset) => asset.id !== assetId)
    setOpenDocuments(remaining)
    if (activeDocumentKey === closingKey) {
      const neighbor = remaining[Math.min(index, remaining.length - 1)] ?? null
      setActiveDocumentKey(
        neighbor ? projectDocumentKey(projectId, neighbor.id) : null,
      )
    }
  }

  const activeDocument =
    activeDocumentKey === null
      ? null
      : openDocuments.find(
          (asset) => projectDocumentKey(projectId, asset.id) === activeDocumentKey,
        ) ?? null
  const desktopActiveDocument =
    activeDocument ?? (isDesktop ? openDocuments[0] ?? null : null)
  const desktopActiveDocumentKey = desktopActiveDocument
    ? projectDocumentKey(projectId, desktopActiveDocument.id)
    : null

  function handleUploadComplete(asset: LibraryAsset) {
    notify.success(`Uploaded ${asset.filename}.`)
    void queryClient.invalidateQueries({
      queryKey: ['library', 'assets', organizationId, projectId],
    })
  }

  function handleUploadQueueSettled() {
    void queryClient.invalidateQueries({
      queryKey: ['library', 'assets', organizationId, projectId],
    })
  }

  const documentDockOpen = isDesktop && openDocuments.length > 0
  const filterWidth = documentDockOpen ? 'min-w-0 w-full text-xs' : 'w-full sm:w-[9.5rem]'
  const browseFilters = (
    <>
      <Select
        onValueChange={(value) =>
          setRouteFilter({ category: value as LibraryCategory })
        }
        value={category}
      >
        <SelectTrigger aria-label="File source" className={filterWidth} size={documentDockOpen ? 'sm' : 'default'} style={documentDockOpen ? typographyStyle('ui.label') : undefined}>
          <SelectValue>{CATEGORY_OPTIONS.find((option) => option.value === category)?.label}</SelectValue>
        </SelectTrigger>
        <SelectContent>
          {CATEGORY_OPTIONS.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <Select
        onValueChange={(value) => setTypeFilter(value as AssetTypeFilter)}
        value={typeFilter}
      >
        <SelectTrigger aria-label="File type" className={filterWidth} size={documentDockOpen ? 'sm' : 'default'} style={documentDockOpen ? typographyStyle('ui.label') : undefined}>
          <SelectValue>{TYPE_FILTERS.find((option) => option.value === typeFilter)?.label}</SelectValue>
        </SelectTrigger>
        <SelectContent>
          {TYPE_FILTERS.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <Select onValueChange={(value) => setSortMode(value as SortMode)} value={sortMode}>
        <SelectTrigger aria-label="Sort files" className={filterWidth} size={documentDockOpen ? 'sm' : 'default'} style={documentDockOpen ? typographyStyle('ui.label') : undefined}>
          <SelectValue>{SORT_OPTIONS.find((option) => option.value === sortMode)?.label}</SelectValue>
        </SelectTrigger>
        <SelectContent>
          {SORT_OPTIONS.map((option) => (
            <SelectItem key={option.value} value={option.value}>
              {option.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </>
  )

  const listPane = (
    <>
            <div className="flex flex-col gap-2 border-b border-border py-3 sm:flex-row sm:items-center sm:justify-between" data-page-toolbar-heading="">
              <p className="text-sm text-muted-foreground">Uploaded files and chat artifacts bound to this project.</p>
              <Button
                className="active:scale-95"
                onClick={openUploader}
                size="sm"
                type="button"
              >
                <IconUpload className="size-4" />
                Upload
              </Button>
            </div>
              <div className="grid gap-3" data-page-toolbar="">
                <div className="flex flex-col gap-2 lg:flex-row lg:items-center">
                  <div className="relative min-w-0 flex-1">
                    <IconSearch className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
                    <Input
                      className="pl-8"
                      onChange={(event) => setSearch(event.target.value)}
                      placeholder="Search by name, type, chat, or artifact id"
                      value={search}
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
                    {browseFilters}
                    <ToggleGroup
                      aria-label="Files view"
                      className="justify-start"
                      onValueChange={(value) => {
                        if (value === 'cards' || value === 'table') {
                          setRouteFilter({ view: value })
                        }
                      }}
                      size="sm"
                      type="single"
                      value={viewMode}
                    >
                      <ToggleGroupItem aria-label="Card view" value="cards">
                        <IconLayoutGrid className="size-4" />
                      </ToggleGroupItem>
                      <ToggleGroupItem aria-label="Table view" value="table">
                        <IconTable className="size-4" />
                      </ToggleGroupItem>
                    </ToggleGroup>
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-muted-foreground" style={typographyStyle('ui.caption')}>
                  <span className="tabular-nums">{filteredAssets.length} shown</span>
                  <span aria-hidden="true">/</span>
                  <span className="tabular-nums">{assets.length} loaded</span>
                  {projectsQuery.isError ? <Badge variant="destructive">Projects unavailable</Badge> : null}
                </div>
              </div>

            <PageSection treatment="divided">
              <AssetSurface
                assets={filteredAssets}
                error={assetsQuery.error}
                isError={assetsQuery.isError}
                isLoading={assetsQuery.isLoading}
                onDetails={setDetailsAsset}
                onDownload={handleDownload}
                onOpen={openDocument}
                onQueueSettled={handleUploadQueueSettled}
                onUploadComplete={handleUploadComplete}
                projectById={projectById}
                projectsUnavailable={projectsUnavailable}
                queryHasFilters={Boolean(search.trim()) || typeFilter !== 'all'}
                projectPublicId={projectId}
                uploadConfig={uploadConfigQuery.data ?? null}
                uploadConfigError={uploadConfigQuery.error}
                uploadConfigLoading={uploadConfigQuery.isLoading}
                viewMode={viewMode}
                organizationPublicId={organizationId}
              />
            </PageSection>
    </>
  )

  return (
    <>
      <div className={documentDockOpen ? "sr-only" : "sticky top-0 z-10 flex min-w-0 items-start gap-2 border-b border-border bg-background py-2 text-xs text-foreground"}
        data-testid="project-library-context" data-context-state={contextState}
        data-organization-id={organizationId} data-project-id={projectId}>
        <span className="min-w-0 flex-1 break-words" title={`${projectLabel} (${projectId})`}>
          <span className="font-medium">{projectLabel}</span><span className="text-muted-foreground"> · Project Files</span>
          {contextState !== 'ready' && <span className="block break-all text-muted-foreground">{projectId}</span>}
        </span>
      </div>
      {documentDockOpen ? (
        <div className="min-h-0" data-project-files-dock="" data-testid="project-files-dock-layout">
          <Tabs
            className="flex h-full min-h-0 flex-col gap-0"
            onValueChange={(value) => {
              if (openDocuments.some((asset) => projectDocumentKey(projectId, asset.id) === value)) {
                setActiveDocumentKey(value)
              }
            }}
            orientation="horizontal"
            value={desktopActiveDocumentKey ?? ''}
          >
            <DockWorkspace
              className="bg-[var(--surface-content-page)]"
              main={
                <div className="flex h-full min-h-0 flex-col">
                  <header
                    className="flex shrink-0 items-center gap-1 overflow-hidden border-b border-border bg-muted/30 px-2"
                    data-testid="project-documents-header"
                    data-workbench-column-chrome-row=""
                    style={{ height: 'var(--shell-chrome-header, 36px)' }}
                  >
                    <div className="flex min-w-0 flex-1 items-center gap-1">
                      <TabsList
                        aria-label="Open project documents"
                        className={dockTabListClassName}
                        data-testid="project-file-tabs"
                        variant="default"
                      >
                        {openDocuments.map((doc) => {
                          const docKey = projectDocumentKey(projectId, doc.id)
                          return (
                            <div className="flex shrink-0 items-center gap-0" key={docKey}>
                              <TabsTrigger
                                className={dockTabTriggerClassName}
                                data-document-key={docKey}
                                data-testid={`project-file-tab-${doc.id}`}
                                style={{ ...typographyStyle('ui.caption'), fontWeight: 500 }}
                                title={basename(doc.filename)}
                                value={docKey}
                              >
                                <span className="max-w-[10rem] truncate">{basename(doc.filename)}</span>
                              </TabsTrigger>
                              <IconTooltip label={`Close ${basename(doc.filename)}`}>
                                <Button
                                  aria-label={`Close ${basename(doc.filename)}`}
                                  className="size-5 shrink-0 text-muted-foreground active:scale-95"
                                  data-testid={`project-file-tab-close-${doc.id}`}
                                  onClick={() => closeDocument(doc.id)}
                                  size="icon-xs"
                                  type="button"
                                  variant="ghost"
                                >
                                  <IconX className="size-3" />
                                </Button>
                              </IconTooltip>
                            </div>
                          )
                        })}
                      </TabsList>
                      <div className="ml-auto flex shrink-0 items-center gap-1">
                        {desktopActiveDocument ? (
                          <FilePreviewActions
                            asset={desktopActiveDocument}
                            onDownload={() => handleDownload(desktopActiveDocument)}
                          />
                        ) : null}
                      </div>
                    </div>
                  </header>
                  {desktopActiveDocument && desktopActiveDocumentKey ? (
                    <TabsContent
                      className="flex min-h-0 flex-1 flex-col overflow-hidden"
                      value={desktopActiveDocumentKey}
                    >
                      <FilePreview
                        asset={desktopActiveDocument}
                        key={desktopActiveDocumentKey}
                        onDownload={handleDownload}
                        scope={scope}
                        showHeader={false}
                      />
                    </TabsContent>
                  ) : null}
                </div>
              }
              scrollSidebar={false}
              showHeader={false}
              showSidebarLabel={false}
              sidebar={
                <div
                  className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden"
                  data-testid="project-files-list-pane"
                >
                  <header
                    className="flex shrink-0 items-center justify-between gap-2 border-b border-border px-3"
                    data-testid="project-files-dock-header"
                    data-workbench-column-chrome-row=""
                    style={{ height: 'var(--shell-chrome-header, 36px)' }}
                  >
                    <h2 className="truncate text-[13px] font-semibold leading-none">Project Files</h2>
                    <Button onClick={openUploader} size="xs" type="button">
                      <IconUpload /><span>Upload</span>
                    </Button>
                  </header>
                  <div className="grid shrink-0 gap-2 border-b border-border px-3 py-2">
                    <InputGroup className="h-7 w-full">
                      <InputGroupAddon>
                        <IconSearch aria-hidden="true" className="size-3.5" />
                      </InputGroupAddon>
                      <InputGroupInput
                        aria-label="Search files"
                        className="h-full min-w-0 text-xs"
                        onChange={(event) => setSearch(event.target.value)}
                        placeholder="Search files…"
                        role="searchbox"
                        style={typographyStyle('ui.body-sm')}
                        value={search}
                      />
                      {search ? (
                        <InputGroupAddon align="inline-end">
                          <InputGroupButton aria-label="Clear file search" onClick={() => setSearch('')} size="icon-xs">
                            <IconX aria-hidden="true" />
                          </InputGroupButton>
                        </InputGroupAddon>
                      ) : null}
                    </InputGroup>
                    <div className="grid min-w-0 grid-cols-3 gap-1.5">
                      {browseFilters}
                    </div>
                  </div>
                  <ProjectFilesDockList
                    activeAssetId={desktopActiveDocument?.id}
                    assets={filteredAssets}
                    error={assetsQuery.isError}
                    loading={assetsQuery.isLoading}
                    onDetails={setDetailsAsset}
                    onDownload={handleDownload}
                    onOpen={openDocument}
                  />
                </div>
              }
              sidebarClassName="bg-muted/45"
              sidebarLabel="Project Files"
              sidebarMinSize="26%"
              title="Documents"
            />
          </Tabs>
        </div>
      ) : activeDocument ? (
        <PageSection data-testid="project-files-mobile-reader" treatment="divided">
          <FilePreview
            asset={activeDocument}
            onBack={() => setActiveDocumentKey(null)}
            onDownload={handleDownload}
            scope={scope}
          />
        </PageSection>
      ) : (
        <div className="min-h-0 flex-1" data-testid="project-files-list-pane">
          {listPane}
        </div>
      )}

        <AssetDetailsDialog
          asset={detailsAsset}
          onDownload={handleDownload}
          onOpenChange={(open) => {
            if (!open) setDetailsAsset(null)
          }}
          projectById={projectById}
          projectsUnavailable={projectsUnavailable}
        />
        <LibraryFileUploader
          config={uploadConfigQuery.data ?? null}
          configError={uploadConfigQuery.error}
          configLoading={uploadConfigQuery.isLoading}
          onOpenChange={setUploaderOpen}
          onQueueSettled={handleUploadQueueSettled}
          onUploadComplete={handleUploadComplete}
          open={uploaderOpen}
          projectPublicId={projectId}
          organizationPublicId={organizationId}
        />
    </>
  )
}

function AssetSurface({
  assets,
  error,
  isError,
  isLoading,
  onDetails,
  onDownload,
  onOpen,
  onQueueSettled,
  onUploadComplete,
  projectById,
  projectsUnavailable,
  queryHasFilters,
  projectPublicId,
  uploadConfig,
  uploadConfigError,
  uploadConfigLoading,
  viewMode,
  organizationPublicId,
}: {
  assets: LibraryAsset[]
  error: unknown
  isError: boolean
  isLoading: boolean
  onDetails: (asset: LibraryAsset) => void
  onDownload: (asset: LibraryAsset) => void
  onOpen: (asset: LibraryAsset) => void
  onQueueSettled: () => void
  onUploadComplete: (asset: LibraryAsset) => void
  projectById: Map<string, Project>
  projectsUnavailable: boolean
  queryHasFilters: boolean
  projectPublicId: string
  uploadConfig: LibraryUploadConfig | null
  uploadConfigError: unknown
  uploadConfigLoading: boolean
  viewMode: ViewMode
  organizationPublicId: string
}) {
  if (isError) {
    return (
      <EmptyAssetState
        actionLabel={null}
        icon={<IconFileDescription className="size-8" />}
        message={error instanceof Error ? error.message : 'Project files failed to load.'}
        title="Files failed to load"
      />
    )
  }

  if (isLoading) {
    return (
      <div className="grid gap-3 p-4 md:grid-cols-2 xl:grid-cols-3">
        {Array.from({ length: 6 }).map((_, index) => (
          <div className="h-36 animate-pulse rounded-md bg-muted" key={index} />
        ))}
      </div>
    )
  }

  if (assets.length === 0) {
    if (!queryHasFilters) {
      return (
        <LibraryFileUploader
          config={uploadConfig}
          configError={uploadConfigError}
          configLoading={uploadConfigLoading}
          onQueueSettled={onQueueSettled}
          onUploadComplete={onUploadComplete}
          projectPublicId={projectPublicId}
          variant="inline"
          organizationPublicId={organizationPublicId}
        />
      )
    }

    return (
      <EmptyAssetState
        actionLabel={null}
        icon={<IconSearch className="size-8" />}
        message="Clear search or filters to broaden the result set."
        title="No matching assets"
      />
    )
  }

  if (viewMode === 'table') {
    return (
      <LibraryAssetTable
        assets={assets}
        onDetails={onDetails}
        onDownload={onDownload}
        onOpen={onOpen}
        projectById={projectById}
        projectsUnavailable={projectsUnavailable}
      />
    )
  }

  return (
    <CardContent className="grid gap-3 p-4 md:grid-cols-2 xl:grid-cols-3">
      {assets.map((asset) => (
        <LibraryAssetCard
          asset={asset}
          key={asset.id}
          onDetails={onDetails}
          onDownload={onDownload}
          onOpen={onOpen}
          projectName={getProjectName(asset, projectById, projectsUnavailable)}
        />
      ))}
    </CardContent>
  )
}

function LibraryAssetCard({
  asset,
  onDetails,
  onDownload,
  onOpen,
  projectName,
}: {
  asset: LibraryAsset
  onDetails: (asset: LibraryAsset) => void
  onDownload: (asset: LibraryAsset) => void
  onOpen: (asset: LibraryAsset) => void
  projectName: string
}) {
  const AssetIcon = getAssetTypeIcon(asset)
  return (
    <Card className="gap-3 rounded-md py-0">
      <CardHeader className="flex-row items-start gap-3 px-4 py-4">
        <div className="flex size-10 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground">
          <AssetIcon className="size-5" />
        </div>
        <div className="min-w-0 flex-1">
          <CardTitle className="truncate text-sm">
            <button
              type="button"
              onClick={() => onOpen(asset)}
              className="max-w-full truncate text-left hover:underline focus-visible:underline focus-visible:outline-none"
            >
              {asset.filename}
            </button>
          </CardTitle>
          <CardDescription className="mt-1 truncate">
            {projectName} / {formatSourceType(asset.source_type)}
          </CardDescription>
        </div>
        <AssetActions asset={asset} onDetails={onDetails} onDownload={onDownload} onOpen={onOpen} />
      </CardHeader>
      <CardContent className="space-y-3 px-4 pb-4">
        <div className="flex flex-wrap gap-1">
          <Badge variant="outline">{getAssetTypeLabel(asset)}</Badge>
          <Badge variant="secondary">{asset.status}</Badge>
        </div>
        <dl className="grid grid-cols-2 gap-2 text-muted-foreground" style={typographyStyle('ui.caption')}>
          <div>
            <dt>Size</dt>
            <dd className="font-medium text-foreground tabular-nums">{formatBytes(asset.byte_size)}</dd>
          </div>
          <div>
            <dt>Created</dt>
            <dd className="font-medium text-foreground tabular-nums">{formatDate(asset.created_at)}</dd>
          </div>
        </dl>
      </CardContent>
    </Card>
  )
}

/*
 * Adapted from OpenAgents Workspace file-grid-items.tsx (FileListHeading and
 * FileListRow, 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * Container-width columns, a constrained filename and per-file actions come
 * from the donor. PDO uses shorter single-line rows inside its document dock.
 */
function ProjectFilesDockList({
  activeAssetId,
  assets,
  error,
  loading,
  onDetails,
  onDownload,
  onOpen,
}: {
  activeAssetId?: string
  assets: LibraryAsset[]
  error: boolean
  loading: boolean
  onDetails: (asset: LibraryAsset) => void
  onDownload: (asset: LibraryAsset) => void
  onOpen: (asset: LibraryAsset) => void
}) {
  if (error || loading || assets.length === 0) {
    const message = error ? 'Files failed to load.' : loading ? 'Loading files…' : 'No matching files.'
    return <p className="px-3 py-4 text-xs text-muted-foreground" role="status">{message}</p>
  }

  return (
    <div className="@container min-h-0 flex-1 overflow-y-auto [&>[data-slot=table-container]]:overflow-visible" data-testid="project-files-dock-scroll">
      <Table className="table-fixed" data-testid="project-files-dock-list">
        <TableHeader className="sticky top-0 z-10 bg-[var(--surface-content-page)]">
          <TableRow className="hover:bg-transparent">
            <TableHead className="h-7 ps-3 text-[11px] text-muted-foreground">Name</TableHead>
            <TableHead className="hidden h-7 w-15 text-right text-[11px] text-muted-foreground @sm:table-cell">Size</TableHead>
            <TableHead className="h-7 w-9"><span className="sr-only">File actions</span></TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {assets.map((asset) => {
            const selected = asset.id === activeAssetId
            const name = basename(asset.filename)
            return (
              <TableRow
                className="h-8 border-border/55 data-[state=selected]:bg-primary/12"
                data-state={selected ? 'selected' : undefined}
                key={asset.id}
              >
                <TableCell className={cn('max-w-0 p-0', selected && 'shadow-[inset_2px_0_0_var(--primary)]')}>
                  <button
                    aria-current={selected || undefined}
                    className="flex h-8 w-full min-w-0 items-center gap-2 px-3 text-start text-xs font-medium leading-none outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                    onClick={() => onOpen(asset)}
                    style={typographyStyle('ui.label')}
                    title={asset.filename}
                    type="button"
                  >
                    {getFileIcon(asset.mime_type, asset.filename, 'size-3.5')}
                    <span className="truncate">{name}</span>
                  </button>
                </TableCell>
                <TableCell className="hidden py-0 text-right text-[11px] text-muted-foreground tabular-nums @sm:table-cell">
                  {formatBytes(asset.byte_size)}
                </TableCell>
                <TableCell className="py-0 pe-2 ps-0 text-right">
                  <AssetActions asset={asset} onDetails={onDetails} onDownload={onDownload} onOpen={onOpen} />
                </TableCell>
              </TableRow>
            )
          })}
        </TableBody>
      </Table>
    </div>
  )
}

function LibraryAssetTable({
  assets,
  onDetails,
  onDownload,
  onOpen,
  projectById,
  projectsUnavailable,
}: {
  assets: LibraryAsset[]
  onDetails: (asset: LibraryAsset) => void
  onDownload: (asset: LibraryAsset) => void
  onOpen: (asset: LibraryAsset) => void
  projectById: Map<string, Project>
  projectsUnavailable: boolean
}) {
  return (
    <div className="overflow-x-auto">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Name</TableHead>
            <TableHead>Type</TableHead>
            <TableHead>Source</TableHead>
            <TableHead>Project</TableHead>
            <TableHead>Size</TableHead>
            <TableHead>Created</TableHead>
            <TableHead className="text-right">Actions</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {assets.map((asset) => {
            const AssetIcon = getAssetTypeIcon(asset)
            return (
              <TableRow key={asset.id}>
                <TableCell>
                  <div className="flex min-w-0 items-center gap-2">
                    <span className="flex size-8 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground">
                      <AssetIcon className="size-4" />
                    </span>
                    <div className="min-w-0">
                      <div className="truncate font-medium">
                        <button
                          type="button"
                          onClick={() => onOpen(asset)}
                          className="max-w-full truncate text-left hover:underline focus-visible:underline focus-visible:outline-none"
                        >
                          {asset.filename}
                        </button>
                      </div>
                      <div className="truncate text-muted-foreground" style={typographyStyle('ui.caption')}>
                        {asset.mime_type}
                      </div>
                    </div>
                  </div>
                </TableCell>
                <TableCell>{getAssetTypeLabel(asset)}</TableCell>
                <TableCell>{formatSourceType(asset.source_type)}</TableCell>
                <TableCell className="max-w-40 truncate">
                  {getProjectName(asset, projectById, projectsUnavailable)}
                </TableCell>
                <TableCell className="tabular-nums">{formatBytes(asset.byte_size)}</TableCell>
                <TableCell className="tabular-nums">{formatDate(asset.created_at)}</TableCell>
                <TableCell>
                  <div className="flex justify-end">
                    <AssetActions asset={asset} onDetails={onDetails} onDownload={onDownload} onOpen={onOpen} />
                  </div>
                </TableCell>
              </TableRow>
            )
          })}
        </TableBody>
      </Table>
    </div>
  )
}

function AssetActions({
  asset,
  onDetails,
  onDownload,
  onOpen,
}: {
  asset: LibraryAsset
  onDetails: (asset: LibraryAsset) => void
  onDownload: (asset: LibraryAsset) => void
  onOpen: (asset: LibraryAsset) => void
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          aria-label={`Open actions for ${asset.filename}`}
          className="active:scale-95"
          size="icon-xs"
          type="button"
          variant="ghost"
        >
          <IconDotsVertical className="size-4" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-44">
        <DropdownMenuGroup>
          <DropdownMenuLabel>Actions</DropdownMenuLabel>
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => onOpen(asset)}>
            <IconFileDescription className="size-4" />
            Open
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => onDetails(asset)}>
            <IconListDetails className="size-4" />
            Details
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => onDownload(asset)}>
            <IconDownload className="size-4" />
            Download
          </DropdownMenuItem>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

function AssetDetailsDialog({
  asset,
  onDownload,
  onOpenChange,
  projectById,
  projectsUnavailable,
}: {
  asset: LibraryAsset | null
  onDownload: (asset: LibraryAsset) => void
  onOpenChange: (open: boolean) => void
  projectById: Map<string, Project>
  projectsUnavailable: boolean
}) {
  return (
    <Dialog onOpenChange={onOpenChange} open={Boolean(asset)}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-2xl">
        {asset ? (
          <>
            <DialogHeader>
              <DialogTitle>{asset.filename}</DialogTitle>
              <DialogDescription>
                {getProjectName(asset, projectById, projectsUnavailable)} / {formatSourceType(asset.source_type)}
              </DialogDescription>
            </DialogHeader>
            <div className="grid gap-4">
              <dl className="grid gap-3 text-sm sm:grid-cols-2">
                <DetailItem label="Artifact ID" value={asset.id} />
                <DetailItem label="Source artifact ID" value={asset.source_artifact_id ?? 'None'} />
                <DetailItem label="MIME type" value={asset.mime_type} />
                <DetailItem label="Size" value={formatBytes(asset.byte_size)} />
                <DetailItem label="Source chat" value={asset.source_chat_session_title ?? asset.source_chat_session_hash ?? 'None'} />
                <DetailItem label="Source chat hash" value={asset.source_chat_session_hash ?? 'None'} />
                <DetailItem label="Checksum" value={asset.checksum_sha256 ?? 'None'} />
                <DetailItem label="Created" value={formatDate(asset.created_at)} />
              </dl>
            </div>
            <DialogFooter>
              <Button onClick={() => onDownload(asset)} type="button">
                <IconDownload className="size-4" />
                Download
              </Button>
            </DialogFooter>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  )
}

function DetailItem({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0 rounded-md border bg-muted/30 p-3">
      <dt className="text-muted-foreground" style={typographyStyle('ui.caption')}>
        {label}
      </dt>
      <dd className="mt-1 break-words font-mono text-xs text-foreground">{value}</dd>
    </div>
  )
}

function EmptyAssetState({
  actionLabel,
  icon,
  message,
  onAction,
  title,
}: {
  actionLabel: string | null
  icon: React.ReactNode
  message: string
  onAction?: () => void
  title: string
}) {
  return (
    <CardContent className="flex min-h-64 items-center justify-center p-6">
      <div className="max-w-sm text-center">
        <div className="mx-auto flex size-12 items-center justify-center rounded-md bg-muted text-muted-foreground">
          {icon}
        </div>
        <h3 className="mt-3 text-sm font-semibold text-foreground">{title}</h3>
        <p className="mt-2 text-muted-foreground" style={typographyStyle('ui.caption')}>
          {message}
        </p>
        {actionLabel && onAction ? (
          <Button className="mt-4 active:scale-95" onClick={onAction} size="sm" type="button">
            <IconUpload className="size-4" />
            {actionLabel}
          </Button>
        ) : null}
      </div>
    </CardContent>
  )
}
