/** Project navigation uses the same destinations on the roster, Files and a selected thread.
 * OpenAgents rail attribution: ../../../third-party/openagents/source-map.json. */
import { Check, ChevronDown, Folder } from 'lucide-react'
import { useQuery } from '@tanstack/react-query'
import { Link, useLocation } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { PdoNavigationRail, PdoOrganizationNavRows, PdoRailLink, railRowClass } from './PdoNavigationRail'
import { PdoOrganizationScopeSelector, PdoOrganizationStaticName, useRailPopupId } from './PdoSidebarScopes'
import { usePdoWorkspaceTabs, workspaceSidebarTabLink } from './PdoWorkspaceRouteTabs'
import { LocalRuntimeModule } from '@/components/local-runtime/LocalRuntimeModule'
import { organizationHomeRoute, organizationProjectsRoute, projectLibraryRoute, projectPageRoutes, projectSessionChatRoute } from '@/lib/app-routes'
import { lastProjectThread } from '@/stores/workbench-view-store'
import type { LibraryScope } from '@/lib/library-route-state'
import { projectNavigationDestinations, projectThreadReturn, withProjectThreads, withThreadReturn, type ProjectPage } from '@/lib/project-context-navigation'
import { listProjects } from '@/lib/projects-client'
import { projectReturnRouteFromAccount } from '@/lib/project-return-route'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import { canonicalProjectPublicId } from '@/lib/route-segments'
import { pdoTaskerOrigin } from '@/lib/tasker-client'

export function useProjectNavigationContext(scope: LibraryScope) {
  const { account } = useAuth()
  const { data } = useQuery({
    queryKey: QUERY_KEYS.organization.projects(scope.organizationPublicId),
    queryFn: () => listProjects(scope.organizationPublicId),
    enabled: Boolean(account && scope.organizationPublicId),
    ...QUERY_POLICY.default,
  })
  const id = canonicalProjectPublicId(scope.projectPublicId)
  const projects = data?.items ?? []
  const project = projects.find((item) => canonicalProjectPublicId(item.project_id) === id)
  const accountProject = account?.organization?.public_id === scope.organizationPublicId && account?.project?.project_id === id
    ? account.project : null
  const label = project?.name || accountProject?.name || 'Project'
  return { account, id, label, project, projects }
}

export function PdoContextSidebar({ scope, page, threadHref }: {
  scope: LibraryScope
  page: ProjectPage
  threadHref?: string
}) {
  const { account, id, label, project, projects } = useProjectNavigationContext(scope)
  const { pathname, search } = useLocation()
  const popupId = useRailPopupId()
  const tabs = usePdoWorkspaceTabs()
  // The Threads destination may point at the account's selected conversation on a
  // project page, but peer destinations must not inherit that return context.
  const selected = threadHref || project?.pdo?.status === 'ready'
    ? projectThreadReturn(scope, threadHref ?? pathname, search, projectReturnRouteFromAccount(account))
    : null
  const saved = !selected && account && project?.membership_role && !project.archived_at && project.pdo?.status === 'ready'
    ? lastProjectThread({ userId: account.user.id, organizationPublicId: scope.organizationPublicId, projectPublicId: id })
    : null
  const thread = selected ?? (saved && projectSessionChatRoute({ ...scope, ...saved }))
  const returnThread = threadHref
    ? projectThreadReturn(scope, threadHref, search, projectReturnRouteFromAccount(account))
    : null
  const settings = workspaceSidebarTabLink(tabs, 'settings', withThreadReturn(projectPageRoutes.settings(scope), returnThread))
  const destination = (item: keyof typeof projectPageRoutes) => {
    if (item === 'threads' && thread) return withProjectThreads(thread)
    const href = projectPageRoutes[item](scope)
    return item === 'library' || item === 'projectFiles' ? href : withThreadReturn(href, returnThread)
  }
  const renderProjectMenu = (expanded: boolean) => (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" aria-label={`Project menu, ${label}`} title={label} className={railRowClass(expanded)}>
          <Folder aria-hidden="true" className="size-4 shrink-0" />
          {expanded && <><span className="min-w-0 flex-1 truncate text-left font-medium text-foreground">{label}</span><ChevronDown aria-hidden="true" className="size-3" /></>}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="right" align="start" sideOffset={8} data-pdo-rail-popup={popupId}
        className="max-h-[70dvh] overflow-y-auto">
        <DropdownMenuGroup>
          <DropdownMenuLabel>{label}</DropdownMenuLabel>
          <DropdownMenuItem asChild><Link {...settings}>Project settings</Link></DropdownMenuItem>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuLabel>Switch project</DropdownMenuLabel>
          {projects.filter((item) => item.membership_role && !item.archived_at).map((item) => (
            <DropdownMenuItem asChild key={item.project_id}>
              <Link to={projectLibraryRoute({ ...scope, projectPublicId: item.project_id })}>
                {item.name}{canonicalProjectPublicId(item.project_id) === id && <Check aria-label="Current project" className="ml-auto size-4" />}
              </Link>
            </DropdownMenuItem>
          ))}
        </DropdownMenuGroup>
        <DropdownMenuItem asChild><Link to={organizationProjectsRoute(scope)}>All projects</Link></DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
  return (
    <PdoNavigationRail context="project" homeHref={organizationHomeRoute(scope)}>
      {(expanded, sidebarScope) => (
        <>
          {expanded && sidebarScope === 'organization' ? (
            <PdoOrganizationScopeSelector routeOrganizationId={scope.organizationPublicId} />
          ) : expanded ? (
            <>
              <PdoOrganizationStaticName routeOrganizationId={scope.organizationPublicId} />
              {renderProjectMenu(true)}
            </>
          ) : renderProjectMenu(false)}
          <nav aria-label={expanded && sidebarScope === 'organization' ? 'Organization navigation' : 'Project navigation'}
            className="mt-4 flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto">
            {expanded && sidebarScope === 'organization' ? (
              <PdoOrganizationNavRows organizationPublicId={scope.organizationPublicId} />
            ) : null}
            {(!expanded || sidebarScope !== 'organization') ? projectNavigationDestinations(Boolean(pdoTaskerOrigin)).map((item) => (
              <PdoRailLink key={item} item={item} expanded={expanded}
                {...workspaceSidebarTabLink(tabs, item, destination(item))} active={page === item} />
            )) : null}
            {account?.user.id && <LocalRuntimeModule
              key={JSON.stringify([account.user.id, scope.organizationPublicId, scope.projectPublicId])}
              principalId={account.user.id} scope={scope} projectName={label} expanded={expanded}
              dotOnly={page === 'threads'} />}
            {!(expanded && sidebarScope === 'organization') ? (
              <div className="mt-auto pt-4">
                <PdoRailLink item="projects" expanded={expanded} to={organizationProjectsRoute(scope)} />
              </div>
            ) : null}
          </nav>
        </>
      )}
    </PdoNavigationRail>
  )
}
