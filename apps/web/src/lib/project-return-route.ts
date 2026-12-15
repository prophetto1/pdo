import { APP_ROUTES, projectLibraryRoute } from '@/lib/app-routes'
import {
  canonicalOrganizationPublicId,
  canonicalProjectPublicId,
} from '@/lib/route-segments'
import { scopeFromRoute } from '@/lib/session-scope'

type ProjectReturnAccount = {
  default_route?: string | null
  organization?: { public_id?: string | null } | null
  project?: { project_id?: string | null } | null
} | null | undefined

function normalizeInternalRoute(route: string | null | undefined) {
  const trimmed = route?.trim()
  if (!trimmed || !trimmed.startsWith('/') || trimmed.startsWith('//')) {
    return null
  }

  try {
    const parsed = new URL(trimmed, 'http://pdo.local')
    return `${parsed.pathname}${parsed.search}${parsed.hash}`
  } catch {
    return null
  }
}

function projectRouteMatches(
  route: string,
  organizationPublicId: string,
  projectPublicId: string,
) {
  const scope = scopeFromRoute(route)
  return Boolean(
    scope
    && scope.organizationPublicId === canonicalOrganizationPublicId(organizationPublicId)
    && scope.projectPublicId === canonicalProjectPublicId(projectPublicId),
  )
}

export function projectReturnRouteFromAccount(account: ProjectReturnAccount) {
  const organizationPublicId = account?.organization?.public_id?.trim()
  const projectPublicId = account?.project?.project_id?.trim()
  if (!organizationPublicId || !projectPublicId) {
    return APP_ROUTES.organizationUnavailable
  }

  const defaultRoute = normalizeInternalRoute(account?.default_route)
  if (
    defaultRoute
    && projectRouteMatches(defaultRoute, organizationPublicId, projectPublicId)
  ) {
    return defaultRoute
  }

  return projectLibraryRoute({ organizationPublicId, projectPublicId })
}
