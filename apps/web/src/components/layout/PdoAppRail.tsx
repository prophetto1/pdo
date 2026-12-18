'use client'

import { Check, ChevronDown, Folder } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { Link, matchPath, useLocation } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { LocalRuntimeModule } from '@/components/local-runtime/LocalRuntimeModule'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { PdoNavigationRail, PdoOrganizationNavRows, PdoRailLink, railRowClass } from '@/components/layout/PdoNavigationRail'
import {
  PdoOrganizationScopeSelector,
  PdoOrganizationStaticName,
  useRailPopupId,
} from '@/components/layout/PdoSidebarScopes'
import { DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { APP_ROUTES, ORGANIZATION_PROJECT_ROUTE_PATTERNS, organizationHomeRoute, organizationProjectsRoute, projectLibraryRoute, projectPageRoutes } from '@/lib/app-routes'
import { currentOrganizationProjectScopeFromPath } from '@/lib/workspace-path'
import { projectNavigationDestinations, type ProjectPage } from '@/lib/project-context-navigation'
import { listProjects } from '@/lib/projects-client'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import { canonicalOrganizationPublicId, canonicalProjectPublicId } from '@/lib/route-segments'
import { pdoTaskerOrigin } from '@/lib/tasker-client'

export function PdoAppRail() {
  const { pathname, search, hash } = useLocation()
  const { account } = useAuth()
  const popupId = useRailPopupId()
  const pathScope = currentOrganizationProjectScopeFromPath(pathname)
  const organizationPublicId = pathScope?.organizationPublicId ?? account?.organization?.public_id
  const org = organizationPublicId ? { organizationPublicId } : null
  const routes = ORGANIZATION_PROJECT_ROUTE_PATTERNS
  const isPage = (pattern: string) => Boolean(matchPath({ path: pattern, end: false }, pathname))
  const projectsQuery = useQuery({
    queryKey: QUERY_KEYS.organization.projects(organizationPublicId ?? ''),
    queryFn: () => listProjects(organizationPublicId ?? ''),
    enabled: Boolean(account && organizationPublicId),
    ...QUERY_POLICY.default,
  })
  if (pathScope?.projectPublicId) {
    const scope = { organizationPublicId: pathScope.organizationPublicId, projectPublicId: pathScope.projectPublicId }
    let page: ProjectPage = 'threads'
    if (isPage(routes.library)) page = 'library'
    if (isPage(routes.projectFiles)) page = 'projectFiles'
    if (isPage(routes.routines)) page = 'routines'
    if (isPage(routes.agents)) {
      const section = new URLSearchParams(search).get('customizations')
      page = section === 'skills' ? 'skills' : section || hash === '#agents-customizations-heading' ? 'settings' : 'agents'
    }
    return <PdoContextSidebar scope={scope} page={page} />
  }

  const accountOrganizationMatches = Boolean(organizationPublicId && account?.organization
    && canonicalOrganizationPublicId(account.organization.public_id)
      === canonicalOrganizationPublicId(organizationPublicId))
  const activeProjectId = accountOrganizationMatches && account?.project?.project_id
    ? account.project.project_id
    : null
  const projects = projectsQuery.data?.items ?? []
  const activeProject = activeProjectId
    ? projects.find((item) =>
      canonicalProjectPublicId(item.project_id) === canonicalProjectPublicId(activeProjectId))
      ?? account?.project
      ?? null
    : null
  const activeProjectName = activeProject && 'name' in activeProject && activeProject.name
    ? activeProject.name
    : activeProjectId ? 'Project' : null
  const projectScope = activeProjectId && organizationPublicId
    ? { organizationPublicId, projectPublicId: activeProjectId }
    : null
  const homeHref = org ? organizationHomeRoute(org) : APP_ROUTES.home
  const projectsHref = org ? organizationProjectsRoute(org) : APP_ROUTES.projects
  const projectDestinations = projectScope
    ? projectNavigationDestinations(Boolean(pdoTaskerOrigin))
    : []

  const renderProjectMenu = (expanded: boolean) => (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" title={activeProjectName ?? 'Choose a project'}
          aria-label={activeProjectName ? `Project menu, ${activeProjectName}` : 'Choose a project'}
          className={railRowClass(expanded)}>
          <Folder aria-hidden="true" className="size-4 shrink-0" />
          {expanded && <>
            <span className="min-w-0 flex-1 truncate text-left font-medium text-foreground">
              {activeProjectName ?? 'Choose a project'}
            </span>
            <ChevronDown aria-hidden="true" className="size-3" />
          </>}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="right" align="start" sideOffset={8} data-pdo-rail-popup={popupId}
        className="max-h-[70dvh] w-64 overflow-y-auto">
        {projectScope && activeProjectName ? <>
          <DropdownMenuGroup>
            <DropdownMenuLabel>{activeProjectName}</DropdownMenuLabel>
            <DropdownMenuItem asChild>
              <Link to={projectPageRoutes.settings(projectScope)}>Project settings</Link>
            </DropdownMenuItem>
          </DropdownMenuGroup>
          <DropdownMenuSeparator />
          <DropdownMenuGroup>
            <DropdownMenuLabel>Switch project</DropdownMenuLabel>
            {projects.filter((item) => item.membership_role && !item.archived_at).map((item) => (
              <DropdownMenuItem asChild key={item.project_id}>
                <Link to={projectLibraryRoute({ ...projectScope, projectPublicId: item.project_id })}>
                  {item.name}
                  {canonicalProjectPublicId(item.project_id) === canonicalProjectPublicId(projectScope.projectPublicId)
                    && <Check aria-label="Current project" className="ml-auto size-4" />}
                </Link>
              </DropdownMenuItem>
            ))}
          </DropdownMenuGroup>
        </> : <DropdownMenuGroup>
          <DropdownMenuLabel>Choose a project</DropdownMenuLabel>
          {projectsQuery.isPending ? <DropdownMenuItem disabled>Loading projects…</DropdownMenuItem> : null}
          {projectsQuery.isError ? <DropdownMenuItem disabled>Could not load projects</DropdownMenuItem> : null}
          {!projectsQuery.isPending && !projectsQuery.isError
            && projects.filter((item) => item.membership_role && !item.archived_at).length === 0
            ? <DropdownMenuItem disabled>No projects available</DropdownMenuItem> : null}
          {projects.filter((item) => item.membership_role && !item.archived_at).map((item) => (
            <DropdownMenuItem asChild key={item.project_id}>
              <Link to={projectLibraryRoute({
                organizationPublicId: organizationPublicId ?? '',
                projectPublicId: item.project_id,
              })}>{item.name}</Link>
            </DropdownMenuItem>
          ))}
        </DropdownMenuGroup>}
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild><Link to={projectsHref}>All projects</Link></DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )

  return (
    <PdoNavigationRail context="organization" homeHref={homeHref}>
      {(expanded, sidebarScope) => (
        <>
          {expanded && sidebarScope === 'organization' ? (
            <PdoOrganizationScopeSelector routeOrganizationId={organizationPublicId} />
          ) : expanded ? (
            <>
              <PdoOrganizationStaticName routeOrganizationId={organizationPublicId} />
              {renderProjectMenu(true)}
            </>
          ) : null}
          <nav aria-label={expanded && sidebarScope === 'organization' ? 'Organization navigation' : 'Project navigation'}
            className="mt-4 flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto">
            {expanded && sidebarScope === 'organization' ? (
              <PdoOrganizationNavRows organizationPublicId={organizationPublicId} />
            ) : null}
            {expanded && sidebarScope === 'project' && projectScope
              ? projectDestinations.map((item) => (
                <PdoRailLink key={item} item={item} expanded={expanded}
                  to={projectPageRoutes[item](projectScope)} />
              ))
              : null}
            {account?.user.id && projectScope ? (
              <LocalRuntimeModule
                key={JSON.stringify([account.user.id, projectScope.organizationPublicId, projectScope.projectPublicId])}
                principalId={account.user.id} scope={projectScope} projectName={activeProjectName ?? 'Project'}
                expanded={expanded} />
            ) : null}
            {!(expanded && sidebarScope === 'organization') ? (
              <div className="mt-auto pt-4">
                <PdoRailLink item="projects" expanded={expanded} to={projectsHref}
                  active={isPage(routes.projects)} />
              </div>
            ) : null}
          </nav>
        </>
      )}
    </PdoNavigationRail>
  )
}
