'use client'

import { matchPath, useLocation } from 'react-router'
import { useAuth } from '@/components/auth/AuthProvider'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { PdoNavigationRail, PdoRailLink } from '@/components/layout/PdoNavigationRail'
import { APP_ROUTES, ORGANIZATION_PROJECT_ROUTE_PATTERNS, organizationHomeRoute, organizationProjectsRoute } from '@/lib/app-routes'
import { currentOrganizationProjectScopeFromPath } from '@/lib/workspace-path'
import type { ProjectPage } from '@/lib/project-context-navigation'

export function PdoAppRail() {
  const { pathname, search, hash } = useLocation()
  const { account } = useAuth()
  const pathScope = currentOrganizationProjectScopeFromPath(pathname)
  const organizationPublicId = pathScope?.organizationPublicId ?? account?.organization?.public_id
  const org = organizationPublicId ? { organizationPublicId } : null
  const routes = ORGANIZATION_PROJECT_ROUTE_PATTERNS
  const isPage = (pattern: string) => Boolean(matchPath({ path: pattern, end: false }, pathname))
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

  return (
    <PdoNavigationRail context="organization" homeHref={org ? organizationHomeRoute(org) : APP_ROUTES.home}>
      {(expanded) => <nav aria-label="Organization navigation" className="mt-4 flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto">
        <PdoRailLink item="projects" expanded={expanded} to={org ? organizationProjectsRoute(org) : APP_ROUTES.projects}
          active={isPage(routes.projects)} />
      </nav>}
    </PdoNavigationRail>
  )
}
