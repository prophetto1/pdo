import { APP_ROUTES, organizationProjectsRoute, projectLibraryRoute, projectSessionChatRoute } from '@/lib/app-routes'
import {
  canonicalOrganizationPublicId,
  canonicalProjectPublicId,
} from '@/lib/route-segments'
import { scopeFromAuthPayload, type AuthScopePayload } from '@/lib/session-scope'
import { currentOrganizationProjectScopeFromPath } from '@/lib/workspace-path'

const INTERNAL_REDIRECT_ORIGIN = 'https://pdo.invalid'
const PUBLIC_AUTH_REDIRECT_ROOTS = [
  APP_ROUTES.authComplete,
  APP_ROUTES.login,
  APP_ROUTES.signup,
  '/register',
] as const

function isPublicAuthRedirectPath(pathname: string): boolean {
  let normalizedPathname: string
  try {
    normalizedPathname = decodeURIComponent(pathname).toLowerCase()
  } catch {
    return true
  }
  return PUBLIC_AUTH_REDIRECT_ROOTS.some((root) => {
    const normalizedRoot = root.toLowerCase()
    return (
      normalizedPathname === normalizedRoot
      || normalizedPathname.startsWith(`${normalizedRoot}/`)
    )
  })
}

export function nextAuthRedirectParam(params: URLSearchParams): string | null {
  return params.get('next') ?? params.get('redirect')
}

function safeInternalRedirect(raw: string | null): string | null {
  if (!raw?.startsWith('/')) return null
  try {
    const redirectUrl = new URL(raw, INTERNAL_REDIRECT_ORIGIN)
    if (redirectUrl.origin !== INTERNAL_REDIRECT_ORIGIN) return null
    if (isPublicAuthRedirectPath(redirectUrl.pathname)) return null
    return `${redirectUrl.pathname}${redirectUrl.search}${redirectUrl.hash}`
  } catch {
    return null
  }
}

function pathnameOnly(path: string): string {
  const boundary = path.search(/[?#]/)
  return boundary === -1 ? path : path.slice(0, boundary)
}

export function safeRedirectForAuthScope(
  raw: string | null,
  organizationPublicId?: string | null,
  projectPublicId?: string | null,
): string | null {
  const path = safeInternalRedirect(raw)
  if (!path) return null

  const redirectScope = currentOrganizationProjectScopeFromPath(pathnameOnly(path))
  if (!redirectScope) return path
  if (!organizationPublicId) return null

  if (
    canonicalOrganizationPublicId(redirectScope.organizationPublicId)
    !== canonicalOrganizationPublicId(organizationPublicId)
  ) return null
  if (
    redirectScope.projectPublicId
    && (
      !projectPublicId
      || canonicalProjectPublicId(redirectScope.projectPublicId)
        !== canonicalProjectPublicId(projectPublicId)
    )
  ) return null
  return path
}

export function defaultRouteForAuthScope(payload: AuthScopePayload): string | null {
  const organizationPublicId = payload.organization?.public_id?.trim()
  if (!organizationPublicId) return null

  const scope = scopeFromAuthPayload(payload)
  if (!scope) return null
  if (scope.organizationPublicId !== canonicalOrganizationPublicId(organizationPublicId)) {
    return null
  }
  const chatHash = payload.chat_session?.chat_hash?.trim()
  return chatHash ? projectSessionChatRoute({ ...scope, chatHash }) : projectLibraryRoute(scope)
}

export function authRedirectDestination(
  payload: AuthScopePayload,
  rawNext?: string | null,
): string {
  const organizationPublicId = payload.organization?.public_id?.trim()
  const allowed = safeRedirectForAuthScope(rawNext ?? null, organizationPublicId, payload.project?.project_id)
  if (allowed) return allowed
  if (!organizationPublicId) return APP_ROUTES.organizationUnavailable

  const projects = organizationProjectsRoute({ organizationPublicId })
  const next = safeInternalRedirect(rawNext ?? null)
  const target = next ? currentOrganizationProjectScopeFromPath(pathnameOnly(next)) : null
  // Another project must be checked against the signed-in member's registry first.
  if (next && target?.projectPublicId
      && canonicalOrganizationPublicId(target.organizationPublicId) === canonicalOrganizationPublicId(organizationPublicId)) {
    return `${projects}?${new URLSearchParams({ open: next })}`
  }
  return projects
}

export function authorizedRegistryReturn(
  raw: string, organizationPublicId: string, projects: ReadonlyArray<{ project_id: string; membership_role: string | null }>,
): string | null {
  const next = safeInternalRedirect(raw)
  if (!next) return null
  const scope = currentOrganizationProjectScopeFromPath(pathnameOnly(next))
  if (!scope?.projectPublicId) return null
  const id = canonicalProjectPublicId(scope.projectPublicId)
  const member = projects.find((project) => project.membership_role && canonicalProjectPublicId(project.project_id) === id)
  return member ? safeRedirectForAuthScope(next, organizationPublicId, member.project_id) : null
}
