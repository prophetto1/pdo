'use client'

/*
 * PDO Projects â€” lifecycle-aware Project Registry (Direction A: path-column operational table).
 * Not a launcher-card dashboard. No standalone Create Agent.
 */

import { type FormEvent, type ReactNode, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { More2Line } from '@mingcute/react'

import { projectNeedsFolderSelection, projectOpenAction, useOpenProject } from '@/hooks/use-open-project'
import { authorizedRegistryReturn } from '@/lib/auth-redirects'
import { isLocalPdoRuntime } from '@/lib/pdo-api'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageHeader, PageSection } from '@/components/layout/PageLayout'
import { Sheet } from '@/components/layout/Sheet'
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
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from '@/components/ui/empty'
import { Field, FieldError, FieldLabel } from '@/components/ui/field'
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
import { organizationProjectsRoute, projectLibraryRoute } from '@/lib/app-routes'
import { notify } from '@/lib/notify'
import {
  deleteProject as deleteProjectRequest,
  listProjects,
  renameProject as renameProjectRequest,
  type Project,
} from '@/lib/projects-client'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'

function formatProjectDate(value: string | undefined) {
  if (!value) return 'â€”'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return 'â€”'
  return new Intl.DateTimeFormat(undefined, {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
  }).format(date)
}

function formatCount(value: number | undefined | null) {
  if (value === undefined || value === null) return 'â€”'
  return new Intl.NumberFormat(undefined).format(value)
}

/** Prefer truthful agent_count when API provides it; otherwise show em dash (not a fake count). */
function projectAgentCount(project: Project) {
  if (typeof project.pdo?.agent_count === 'number') return project.pdo.agent_count
  if (typeof project.agent_count === 'number') return project.agent_count
  return null
}

function projectPdoLabel(project: Project) {
  if (project.pdo?.status === 'ready') return '.pdo ready'
  if (project.pdo?.status === 'invalid') return '.pdo needs attention'
  if (project.pdo?.status === 'uninitialized') return '.pdo will initialize on open'
  if (project.pdo?.status === 'unavailable') {
    const hosted = typeof window !== 'undefined' && !isLocalPdoRuntime(window.location.href)
    return hosted ? 'Local folder unavailable online' : 'Attached folder unavailable'
  }
  return 'Local folder not attached'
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

  const [projectCreationOpen, setProjectCreationOpen] = useState(initialCreateOpen)
  const [projectToAttach, setProjectToAttach] = useState<Project | null>(null)
  const [projectToRename, setProjectToRename] = useState<Project | null>(null)
  const [projectToRemove, setProjectToRemove] = useState<Project | null>(null)
  const { openProject, isOpeningProject, openingProjectId } = useOpenProject(organizationId, setProjectToAttach)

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
    setProjectCreationOpen(true)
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

  function startNewProject() {
    if (!organizationId || projectCreationOpen) return
    setProjectCreationOpen(true)
  }

  function setCreationOpen(nextOpen: boolean) {
    setProjectCreationOpen(nextOpen)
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
              <Table className="min-w-[56rem] table-fixed">
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-[22%] pl-5">Project</TableHead>
                    <TableHead className="hidden w-[32%] sm:table-cell">Local path</TableHead>
                    <TableHead className="w-[12%]">Agents</TableHead>
                    <TableHead className="w-[16%]">Last modified</TableHead>
                    <TableHead className="w-[12%] text-right">Open</TableHead>
                    <TableHead className="w-[6%] pr-5 text-right">
                      <span className="sr-only">More</span>
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {isLoading ? (
                    Array.from({ length: 4 }).map((_, index) => (
                      <TableRow key={`skeleton-${index}`}>
                        <TableCell className="pl-5">
                          <Skeleton className="h-4 w-28" />
                          <Skeleton className="mt-2 h-3 w-40 sm:hidden" />
                        </TableCell>
                        <TableCell className="hidden sm:table-cell">
                          <Skeleton className="h-4 w-full max-w-xs" />
                        </TableCell>
                        <TableCell>
                          <Skeleton className="h-4 w-8" />
                        </TableCell>
                        <TableCell>
                          <Skeleton className="h-4 w-20" />
                        </TableCell>
                        <TableCell>
                          <Skeleton className="ml-auto h-8 w-14" />
                        </TableCell>
                        <TableCell className="pr-5">
                          <Skeleton className="ml-auto h-8 w-8" />
                        </TableCell>
                      </TableRow>
                    ))
                  ) : !isError && projects.length === 0 ? (
                    <TableRow>
                      <TableCell className="p-0" colSpan={6}>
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
                      const path = projectLocalPath(project)
                      const isOpening = openingProjectId === project.project_id
                      const label = isOpening ? 'Opening...' : projectOpenAction(project)
                      const pathFallback =
                        project.pdo?.status === 'unavailable'
                          ? 'Unavailable on this host'
                          : 'Not attached'
                      return (
                        <TableRow key={project.project_id}>
                          <TableCell className="whitespace-normal pl-5 align-top">
                            <div className="truncate font-medium text-foreground">
                              {project.name}
                            </div>
                            <div
                              className={
                                project.pdo?.status === 'ready'
                                  ? 'mt-1 text-xs text-emerald-700 dark:text-emerald-300'
                                  : project.pdo?.status === 'invalid'
                                      || project.pdo?.status === 'unavailable'
                                    ? 'mt-1 text-xs text-destructive'
                                    : project.pdo?.status === 'uninitialized'
                                      ? 'mt-1 text-xs text-amber-700 dark:text-amber-300'
                                      : 'mt-1 text-xs text-muted-foreground'
                              }
                            >
                              {projectPdoLabel(project)}
                            </div>
                            <div
                              className="mt-1 truncate font-mono text-xs text-muted-foreground sm:hidden"
                              title={path ?? undefined}
                            >
                              {path ?? pathFallback}
                            </div>
                          </TableCell>
                          <TableCell className="hidden whitespace-normal align-top sm:table-cell">
                            <span
                              className="block truncate font-mono text-xs text-muted-foreground"
                              title={path ?? undefined}
                            >
                              {path ?? pathFallback}
                            </span>
                          </TableCell>
                          <TableCell className="align-top tabular-nums text-muted-foreground">
                            {formatCount(projectAgentCount(project))}
                          </TableCell>
                          <TableCell className="align-top tabular-nums text-muted-foreground">
                            {formatProjectDate(project.updated_at || project.created_at)}
                          </TableCell>
                          <TableCell className="align-top text-right">
                            <Button
                              className="active:scale-95"
                              disabled={
                                isOpeningProject
                              }
                              size="sm"
                              type="button"
                              variant="outline"
                              onClick={() => void openProject(project)}
                            >
                              {label}
                            </Button>
                          </TableCell>
                          <TableCell className="pl-2 pr-5 align-top">
                            <div className="flex justify-end">
                              <ProjectActionsMenu
                                onRemove={() => setProjectToRemove(project)}
                                onRename={() => setProjectToRename(project)}
                                onOpen={() => void openProject(project)}
                                onLibrary={() => navigate(projectLibraryRoute({ organizationPublicId: organizationId!, projectPublicId: project.project_id }))}
                                openLabel={label}
                                isOpening={isOpening}
                                isDisabled={
                                  isOpeningProject
                                }
                                project={project}
                              />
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
        <ProjectCreationDialogFlow
          onOpenChange={setCreationOpen}
          open={projectCreationOpen}
          organizationPublicId={organizationId}
        />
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

function ProjectActionsMenu({
  onRemove,
  onRename,
  onOpen,
  onLibrary,
  openLabel,
  isOpening,
  isDisabled,
  project,
}: {
  onRemove: () => void
  onRename: () => void
  onOpen: () => void
  onLibrary: () => void
  openLabel: string
  isOpening: boolean
  isDisabled: boolean
  project: Project
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          aria-label={`More actions for ${project.name}`}
          className="active:scale-95"
          size="icon-sm"
          type="button"
          variant="ghost"
        >
          <More2Line aria-hidden="true" className="size-4 text-foreground" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-48">
        <DropdownMenuItem disabled={isDisabled || isOpening} onSelect={onOpen}>
          {isOpening ? 'Opening...' : openLabel}
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={onLibrary}>Files</DropdownMenuItem>
        <DropdownMenuItem onSelect={onRename}>Rename</DropdownMenuItem>
        <DropdownMenuItem
          disabled={isDisabled || isOpening}
          onSelect={onRemove}
          variant="destructive"
        >
          Remove from registry
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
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
              {isSubmitting ? 'Renamingâ€¦' : 'Rename'}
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
            {isSubmitting ? 'Removingâ€¦' : 'Remove from registry'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
