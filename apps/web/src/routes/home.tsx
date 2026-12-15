'use client'

import { useQuery } from '@tanstack/react-query'
import { ArrowRight, Files, Folder, MessagesSquare, Users } from 'lucide-react'
import { Link, useNavigate, useParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageHeader, PageSection } from '@/components/layout/PageLayout'
import { Sheet } from '@/components/layout/Sheet'
import { Button } from '@/components/ui/button'
import { organizationProjectsRoute, projectAgentsRoute, projectLibraryRoute } from '@/lib/app-routes'
import { projectOpenAction, useOpenProject } from '@/hooks/use-open-project'
import { listProjects } from '@/lib/projects-client'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import { canonicalOrganizationPublicId } from '@/lib/route-segments'

export default function HomePage({ destination = 'chat' }: { destination?: 'chat' | 'agents' }) {
  const { organizationPublicId } = useParams()
  const { account } = useAuth()
  const navigate = useNavigate()
  const organizationId = organizationPublicId?.trim() || null
  const agents = destination === 'agents'
  const { openProject, openingProjectId, isOpeningProject } = useOpenProject(organizationId, (project) => {
    if (organizationId) navigate(organizationProjectsRoute({ organizationPublicId: organizationId }) + '?' + new URLSearchParams({ attach: project.project_id }))
  })
  const registry = useQuery({
    queryKey: QUERY_KEYS.organization.projects(organizationId),
    queryFn: () => listProjects(organizationId!),
    enabled: Boolean(organizationId),
    ...QUERY_POLICY.default,
  })
  const organization = account?.organization
  const organizationName = organization && organizationId
    && canonicalOrganizationPublicId(organization.public_id) === canonicalOrganizationPublicId(organizationId)
    ? organization.name : undefined
  const projects = [...(registry.data?.items ?? [])]
  if (agents) projects.sort((a, b) => a.name.localeCompare(b.name))
  else projects.sort((a, b) => (Date.parse(b.updated_at) || 0) - (Date.parse(a.updated_at) || 0))
  const visible = agents ? projects : projects.slice(0, 4)
  return (
    <AppShell stageVariant="workbench-columns">
      <Sheet className="min-h-0 min-w-0 flex-1">
        <div className="min-h-0 flex-1 overflow-y-auto">
          <PageFrame pageId="home">
            <PageHeader eyebrow={organizationName || 'Organization'} title={agents ? 'Agents' : 'Home'}
              description={agents ? 'Choose a project to see its agents.' : 'Open a project to continue its conversation.'} />
            <PageSection aria-labelledby="home-project-list">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
                <h2 id="home-project-list" className="text-base font-semibold">{agents ? 'Choose a project' : 'Recently updated projects'}</h2>
                {organizationId && <Button asChild size="sm" variant="outline">
                  <Link to={organizationProjectsRoute({ organizationPublicId: organizationId })}>View all projects<ArrowRight aria-hidden="true" className="size-4" /></Link>
                </Button>}
              </div>
              {!organizationId || registry.isError ? (
                <div role="alert" className="rounded-md border border-border p-4">
                  <p>Projects could not be loaded for this organization.</p>
                  {organizationId && <Button size="sm" variant="outline" className="mt-3" onClick={() => void registry.refetch()}>Try again</Button>}
                </div>
              ) : registry.isPending ? (
                <p role="status" className="py-4 text-sm text-muted-foreground">Loading projects...</p>
              ) : visible.length === 0 ? (
                <p className="rounded-md border border-border p-4 text-sm">No projects are available to you in this organization.</p>
              ) : (
                <ul className="divide-y divide-border overflow-hidden rounded-lg border border-border">
                  {visible.map((project) => {
                    const scope = { organizationPublicId: organizationId, projectPublicId: project.project_id }
                    const name = <span className="min-w-0 flex-1"><span className="block truncate font-medium">{project.name}</span>
                      {project.description && <span className="block truncate text-sm text-muted-foreground">{project.description}</span>}
                    </span>
                    const rowClass = 'flex min-h-16 min-w-0 flex-1 items-center gap-3 rounded-md px-3 py-2 text-left hover:bg-muted focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring'
                    const action = projectOpenAction(project)
                    return <li key={project.project_id} className="flex items-center gap-2 px-1">
                      {agents ? <Link to={projectAgentsRoute(scope)} aria-label={`Open ${project.name} agents`} className={rowClass}>
                        <Users aria-hidden="true" className="size-5 shrink-0 text-muted-foreground" />{name}<ArrowRight aria-hidden="true" className="size-4" />
                      </Link> : <>
                        <button type="button" disabled={isOpeningProject} aria-label={`${action} ${project.name}`}
                          onClick={() => openProject(project)} className={rowClass}>
                          <Folder aria-hidden="true" className="size-5 shrink-0 text-muted-foreground" />{name}
                          {action === 'Open' && <MessagesSquare aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />}
                          <span className="text-sm">{openingProjectId === project.project_id ? 'Opening...' : action}</span>
                        </button>
                        <Link to={projectLibraryRoute(scope)} aria-label={`Open ${project.name} Files`}
                          className="mr-2 inline-flex min-h-9 shrink-0 items-center gap-1.5 rounded px-2 text-sm text-muted-foreground hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring">
                          <Files aria-hidden="true" className="size-4" />Files
                        </Link>
                      </>}
                    </li>
                  })}
                </ul>
              )}
            </PageSection>
          </PageFrame>
        </div>
      </Sheet>
    </AppShell>
  )
}
