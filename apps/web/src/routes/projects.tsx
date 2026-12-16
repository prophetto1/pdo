'use client'

import { type FormEvent, type ReactNode, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight, Trash2 } from 'lucide-react'

import { projectNeedsFolderSelection } from '@/hooks/use-open-project'
import { authorizedRegistryReturn } from '@/lib/auth-redirects'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageHeader, PageSection } from '@/components/layout/PageLayout'
import { Sheet } from '@/components/layout/Sheet'
import { CreateProjectDialog } from '@/components/projects/CreateProjectDialog'
import { ProjectCreationDialogFlow } from '@/components/projects/ProjectCreationDialogFlow'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { TooltipProvider } from '@/components/ui/tooltip'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from '@/components/ui/empty'
import { Field, FieldError, FieldLabel } from '@/components/ui/field'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { typographyStyle } from '@/lib/design-system'
import { organizationProjectsRoute, projectProjectFilesRoute } from '@/lib/app-routes'
import { notify } from '@/lib/notify'
import {
  createCloudProject,
  deleteProject as deleteProjectRequest,
  listProjects,
  projectLocationLabel,
  renameProject as renameProjectRequest,
  type CloudProjectCreateInput,
  type Project,
} from '@/lib/projects-client'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'

function formatProjectDate(value: string | undefined) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return new Intl.DateTimeFormat(undefined, {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  }).format(date)
}

function formatCount(value: number | undefined | null) {
  if (value === undefined || value === null) return '—'
  return new Intl.NumberFormat(undefined).format(value)
}

function projectAgentCount(project: Project) {
  if (typeof project.agent_count === 'number') return project.agent_count
  return project.pdo?.status === 'ready' ? project.pdo.agent_count : null
}

function projectLocalPath(project: Project) {
  const path = project.local_path?.trim()
  return path || null
}

function ProjectsShell({
  children,
}: {
  children: ReactNode
}) {
  return (
    <TooltipProvider delayDuration={150}>
      <AppShell stageVariant="workbench-columns">
        {children}
      </AppShell>
    </TooltipProvider>
  )
}

type ProjectsPageProps = {
  initialCreateOpen?: boolean
}

export default function ProjectsPage({
  initialCreateOpen = false,
}: ProjectsPageProps) {
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const queryClient = useQueryClient()
  const { organizationPublicId } = useParams<{ organizationPublicId?: string }>()
  const organizationId = organizationPublicId?.trim() || null
  const projectsRoute = organizationId
    ? organizationProjectsRoute({ organizationPublicId: organizationId })
    : null

  const [creationMode, setCreationMode] = useState<'cloud' | 'folder' | null>(initialCreateOpen ? 'cloud' : null)
  const projectCreationOpen = creationMode !== null
  const [projectToAttach, setProjectToAttach] = useState<Project | null>(null)
  const [projectToRename, setProjectToRename] = useState<Project | null>(null)
  const [projectToRemove, setProjectToRemove] = useState<Project | null>(null)

  const projectsQuery = useQuery({
    queryKey: QUERY_KEYS.organization.projects(organizationId),
    queryFn: () => listProjects(organizationId!),
    enabled: Boolean(organizationId),
    ...QUERY_POLICY.default,
  })

  const projects = useMemo(() => {
    const items = projectsQuery.data?.items ?? []
    return [...items].sort((a, b) => {
      const aTime = Date.parse(a.updated_at || a.created_at || '') || 0
      const bTime = Date.parse(b.updated_at || b.created_at || '') || 0
      return bTime - aTime
    })
  }, [projectsQuery.data?.items])

  const projectCount = projects.length

  useEffect(() => {
    const requested = searchParams.getAll('open')
    if (!requested.length || !organizationId || !projectsQuery.isSuccess) return
    const destination = requested.length === 1
      ? authorizedRegistryReturn(requested[0], organizationId, projectsQuery.data.items)
      : null
    if (destination) {
      void navigate(destination, { replace: true })
    } else {
      const next = new URLSearchParams(searchParams)
      next.delete('open')
      setSearchParams(next, { replace: true })
    }
  }, [organizationId, projectsQuery.data, projectsQuery.isSuccess, searchParams, setSearchParams, navigate])

  useEffect(() => {
    if (!organizationId || searchParams.get('new') !== 'project') return
    setCreationMode('cloud')
    const next = new URLSearchParams(searchParams)
    next.delete('new')
    setSearchParams(next, { replace: true })
  }, [organizationId, searchParams, setSearchParams])

  useEffect(() => {
    const projectId = searchParams.get('attach')
    if (!organizationId || !projectId || !projectsQuery.isSuccess) return

    const next = new URLSearchParams(searchParams)
    next.delete('attach')
    setSearchParams(next, { replace: true })

    const project = projectsQuery.data.items.find((item) => item.project_id === projectId)
    if (project && projectNeedsFolderSelection(project)) {
      setProjectToAttach(project)
    }
  }, [organizationId, projectsQuery.data, projectsQuery.isSuccess, searchParams, setSearchParams])

  const renameProjectMutation = useMutation({
    mutationFn: (input: { projectId: string; name: string }) =>
      renameProjectRequest(organizationId!, input.projectId, { name: input.name }),
    onSuccess: async () => {
      setProjectToRename(null)
      notify.success('Project renamed.')
      await queryClient.invalidateQueries({
        queryKey: QUERY_KEYS.organization.projects(organizationId),
      })
    },
    onError: (error) => {
      notify.error(error instanceof Error ? error.message : 'Project rename failed.')
    },
  })

  const removeProjectMutation = useMutation({
    mutationFn: (projectId: string) => deleteProjectRequest(organizationId!, projectId),
    onSuccess: async () => {
      setProjectToRemove(null)
      notify.success('Project removed from the registry.')
      await queryClient.invalidateQueries({
        queryKey: QUERY_KEYS.organization.projects(organizationId),
      })
    },
    onError: (error) => {
      notify.error(error instanceof Error ? error.message : 'Could not remove project from registry.')
    },
  })

  const cloudCreation = useMutation({
    mutationFn: (input: CloudProjectCreateInput) => createCloudProject(organizationId!, input),
    onSuccess: ({ project_id }) => {
      if (!organizationId) return
      setCreationMode(null)
      void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.organization.projects(organizationId) })
      void navigate(projectProjectFilesRoute({ organizationPublicId: organizationId, projectPublicId: project_id }), {
        replace: initialCreateOpen,
      })
    },
  })

  function startNewProject() {
    if (!organizationId || projectCreationOpen) return
    setCreationMode('cloud')
  }

  function setCreationOpen(nextOpen: boolean) {
    setCreationMode(nextOpen ? 'folder' : null)
    if (!nextOpen && initialCreateOpen && projectsRoute) {
      navigate(projectsRoute, { replace: true })
    }
  }

  if (!organizationId) {
    return (
      <ProjectsShell>
        <Sheet className="min-h-0 min-w-0 flex-1">
          <div className="flex flex-1 items-center justify-center p-6">
            <Alert className="max-w-md" variant="destructive">
              <AlertTitle>Organization required</AlertTitle>
              <AlertDescription>
                An organization context is required before the project registry can load.
              </AlertDescription>
            </Alert>
          </div>
        </Sheet>
      </ProjectsShell>
    )
  }

  const isLoading = projectsQuery.isLoading || (projectsQuery.isFetching && !projectsQuery.data)
  const isError = projectsQuery.isError

  return (
    <ProjectsShell>
      <Sheet className="min-h-0 min-w-0 flex-1">
        <ScrollArea className="min-h-0 flex-1" viewportClassName="min-h-0">
          <PageFrame pageId="projects" data-table-content-spine="projects">
            <PageHeader
              title="Project registry"
              description={projectsQuery.data
                    ? `${projectCount} ${projectCount === 1 ? 'project' : 'projects'}`
                    : 'Projects in this organization'}
              actions={<Button
                className="active:scale-95"
                aria-disabled={projectCreationOpen}
                onClick={() => startNewProject()}
                size="sm"
                type="button"
              >
                New Project
              </Button>}
            />

            {isError ? (
              <Alert variant="destructive">
                <AlertTitle>Registry failed to load</AlertTitle>
                <AlertDescription className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                  <span>
                    {projectsQuery.error instanceof Error
                      ? projectsQuery.error.message
                      : 'Projects could not be loaded.'}
                  </span>
                  <Button
                    className="active:scale-95 w-fit"
                    onClick={() => void projectsQuery.refetch()}
                    size="sm"
                    type="button"
                    variant="outline"
                  >
                    Retry
                  </Button>
                </AlertDescription>
              </Alert>
            ) : null}

            <PageSection
              aria-busy={isLoading || undefined}
              treatment="divided"
            >
              <Table className="table-fixed">
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-3 sm:pl-5">Project</TableHead>
                    <TableHead className="w-24 md:w-[19%]">Location</TableHead>
                    <TableHead className="hidden w-[12%] md:table-cell">Agents</TableHead>
                    <TableHead className="hidden w-[18%] md:table-cell">Last modified</TableHead>
                    <TableHead className="w-28">
                      <span className="sr-only">Actions</span>
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {isLoading ? (
                    Array.from({ length: 4 }).map((_, index) => (
                      <TableRow key={`skeleton-${index}`}>
                        <TableCell className="pl-3 sm:pl-5">
                          <Skeleton className="h-4 w-full max-w-28" />
                          <Skeleton className="mt-2 h-3 w-full max-w-40 md:hidden" />
                        </TableCell>
                        <TableCell>
                          <Skeleton className="h-5 w-full max-w-16" />
                        </TableCell>
                        <TableCell className="hidden md:table-cell">
                          <Skeleton className="h-4 w-8" />
                        </TableCell>
                        <TableCell className="hidden md:table-cell">
                          <Skeleton className="h-4 w-20" />
                        </TableCell>
                        <TableCell className="pr-3 sm:pr-4">
                          <div className="flex justify-end gap-2">
                            <Skeleton className="size-10 sm:size-8" />
                            <Skeleton className="size-10 sm:size-8" />
                          </div>
                        </TableCell>
                      </TableRow>
                    ))
                  ) : !isError && projects.length === 0 ? (
                    <TableRow>
                      <TableCell className="p-0" colSpan={5}>
                        <Empty className="border-0 py-12">
                          <EmptyHeader>
                            <EmptyTitle>No projects yet</EmptyTitle>
                            <EmptyDescription>
                              Create a project by choosing a local folder on this host. Agents are
                              scoped inside projects.
                            </EmptyDescription>
                          </EmptyHeader>
                          <EmptyContent>
                            <Button
                              className="active:scale-95"
                              aria-disabled={projectCreationOpen}
                              onClick={() => startNewProject()}
                              type="button"
                            >
                              New Project
                            </Button>
                          </EmptyContent>
                        </Empty>
                      </TableCell>
                    </TableRow>
                  ) : !isError ? (
                    projects.map((project) => {
                      const location = projectLocationLabel(project)
                      const agentCount = projectAgentCount(project)
                      const modified = formatProjectDate(project.updated_at || project.created_at)
                      const destination = projectProjectFilesRoute({
                        organizationPublicId: organizationId!,
                        projectPublicId: project.project_id,
                      })
                      return (
                        <TableRow key={project.project_id}>
                          <TableCell className="pl-3 sm:pl-5">
                            <IconTooltip label={`${project.name} · Double-click to rename`}>
                              <button
                                aria-label={`Rename ${project.name}`}
                                className="block max-w-full cursor-pointer truncate rounded-sm text-left font-medium text-foreground select-none hover:underline focus-visible:outline-2 focus-visible:outline-ring"
                                onClick={(event) => {
                                  const pointer = event.nativeEvent
                                  if (event.detail === 0 || ('pointerType' in pointer && pointer.pointerType === 'touch')) {
                                    setProjectToRename(project)
                                  }
                                }}
                                onDoubleClick={() => setProjectToRename(project)}
                                type="button"
                              >
                                {project.name}
                              </button>
                            </IconTooltip>
                            <div className="mt-1 flex flex-wrap gap-x-2 text-xs text-muted-foreground md:hidden">
                              <span>{agentCount === null ? '— agents' : `${formatCount(agentCount)} ${agentCount === 1 ? 'agent' : 'agents'}`}</span>
                              <span aria-label={`Last modified ${modified}`}>{modified}</span>
                            </div>
                          </TableCell>
                          <TableCell>
                            <span className="inline-flex rounded-md border border-border bg-muted/30 px-2 py-0.5 text-xs text-foreground">
                              {location}
                            </span>
                          </TableCell>
                          <TableCell className="hidden tabular-nums text-muted-foreground md:table-cell">
                            {formatCount(agentCount)}
                          </TableCell>
                          <TableCell className="hidden tabular-nums text-muted-foreground md:table-cell">
                            {modified}
                          </TableCell>
                          <TableCell className="pr-3 sm:pr-4">
                            <div className="flex justify-end gap-2">
                              <IconTooltip label="Open project">
                                <Button asChild className="max-sm:size-10 pointer-coarse:size-10" size="icon-sm" variant="outline">
                                  <Link aria-label={`Open project ${project.name}`} to={destination}>
                                    <ArrowUpRight aria-hidden="true" className="size-4" />
                                  </Link>
                                </Button>
                              </IconTooltip>
                              <IconTooltip label="Remove project">
                                <Button
                                  aria-label={`Remove project ${project.name}`}
                                  className="text-muted-foreground hover:text-destructive max-sm:size-10 pointer-coarse:size-10"
                                  onClick={() => setProjectToRemove(project)}
                                  size="icon-sm"
                                  type="button"
                                  variant="outline"
                                >
                                  <Trash2 aria-hidden="true" className="size-4" />
                                </Button>
                              </IconTooltip>
                            </div>
                          </TableCell>
                        </TableRow>
                      )
                    })
                  ) : null}
                </TableBody>
              </Table>
            </PageSection>
          </PageFrame>
        </ScrollArea>
      </Sheet>

      {organizationId ? (
        <>
          <CreateProjectDialog
            isSubmitting={cloudCreation.isPending}
            onCreate={async (input) => { await cloudCreation.mutateAsync(input) }}
            onOpenChange={(open) => { if (!open) setCreationOpen(false) }}
            onUseWorkingFolder={() => setCreationMode('folder')}
            open={creationMode === 'cloud'}
          />
          <ProjectCreationDialogFlow
            onOpenChange={setCreationOpen}
            open={creationMode === 'folder'}
            organizationPublicId={organizationId}
          />
        </>
      ) : null}

      {projectToAttach ? (
        <ProjectCreationDialogFlow
          existingProject={projectToAttach}
          onOpenChange={(nextOpen) => {
            if (!nextOpen) setProjectToAttach(null)
          }}
          open
          organizationPublicId={organizationId}
        />
      ) : null}

      <RenameProjectDialog
        isSubmitting={renameProjectMutation.isPending}
        onOpenChange={(open) => {
          if (!open) setProjectToRename(null)
        }}
        onRename={async (name) => {
          if (!projectToRename) return
          await renameProjectMutation.mutateAsync({
            projectId: projectToRename.project_id,
            name,
          })
        }}
        project={projectToRename}
      />

      <RemoveProjectDialog
        isSubmitting={removeProjectMutation.isPending}
        onOpenChange={(open) => {
          if (!open) setProjectToRemove(null)
        }}
        onRemove={async () => {
          if (!projectToRemove) return
          await removeProjectMutation.mutateAsync(projectToRemove.project_id)
        }}
        project={projectToRemove}
      />
    </ProjectsShell>
  )
}

function RenameProjectDialog({
  isSubmitting,
  onOpenChange,
  onRename,
  project,
}: {
  isSubmitting: boolean
  onOpenChange: (open: boolean) => void
  onRename: (name: string) => Promise<void>
  project: Project | null
}) {
  const [name, setName] = useState(project?.name ?? '')
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    setName(project?.name ?? '')
    setError(null)
  }, [project])

  async function submitRename(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const trimmed = name.trim()
    if (!trimmed) {
      setError('Enter a project name.')
      return
    }
    await onRename(trimmed)
  }

  return (
    <Dialog open={Boolean(project)} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="text-sm">Rename project</DialogTitle>
          <DialogDescription className="text-xs">
            Update the project name shown in Product Development Operations.
          </DialogDescription>
        </DialogHeader>
        <form className="grid gap-4" onSubmit={submitRename}>
          <Field data-invalid={error ? true : undefined}>
            <FieldLabel htmlFor="pdo-rename-project">Project name</FieldLabel>
            <Input
              autoFocus
              aria-invalid={error ? true : undefined}
              aria-label="Project name"
              id="pdo-rename-project"
              onChange={(event) => {
                setError(null)
                setName(event.target.value)
              }}
              value={name}
            />
            {error ? <FieldError>{error}</FieldError> : null}
          </Field>
          <DialogFooter>
            <Button
              className="active:scale-95"
              disabled={isSubmitting}
              onClick={() => onOpenChange(false)}
              type="button"
              variant="outline"
            >
              Cancel
            </Button>
            <Button className="active:scale-95" disabled={isSubmitting} type="submit">
              {isSubmitting ? 'Renaming…' : 'Rename'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

function RemoveProjectDialog({
  isSubmitting,
  onOpenChange,
  onRemove,
  project,
}: {
  isSubmitting: boolean
  onOpenChange: (open: boolean) => void
  onRemove: () => Promise<void>
  project: Project | null
}) {
  const path = project ? projectLocalPath(project) : null

  return (
    <Dialog open={Boolean(project)} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="text-sm">Remove from registry</DialogTitle>
          <DialogDescription className="text-xs">
            Remove {project?.name ?? 'this project'} from the PDO project registry.
            {path ? (
              <>
                {' '}
                This does not delete files on disk at{' '}
                <span className="font-mono">{path}</span>.
              </>
            ) : (
              <> This does not delete files on disk.</>
            )}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button
            className="active:scale-95"
            disabled={isSubmitting}
            onClick={() => onOpenChange(false)}
            type="button"
            variant="outline"
          >
            Cancel
          </Button>
          <Button
            className="active:scale-95"
            disabled={isSubmitting}
            onClick={() => void onRemove()}
            type="button"
            variant="destructive"
          >
            {isSubmitting ? 'Removing…' : 'Remove from registry'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
