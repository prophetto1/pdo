import {
  canonicalOrganizationPublicId,
  canonicalProjectPublicId,
  canonicalSessionHash,
  organizationUrlSegment,
  projectUrlSegment,
  sessionUrlSegment,
} from '@/lib/route-segments'

export type ClientSessionScope = {
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
}

function canonicalSessionScope(scope: ClientSessionScope): ClientSessionScope {
  return {
    organizationPublicId: canonicalOrganizationPublicId(scope.organizationPublicId),
    projectPublicId: canonicalProjectPublicId(scope.projectPublicId),
    sessionHash: canonicalSessionHash(scope.sessionHash),
  }
}

export function scopeQueryString(scope: ClientSessionScope): string {
  const canonical = canonicalSessionScope(scope)
  const params = new URLSearchParams()
  params.set('organization_public_id', canonical.organizationPublicId)
  params.set('project_public_id', canonical.projectPublicId)
  params.set('session_hash', canonical.sessionHash)
  return params.toString()
}

export function scopedApiPath(path: string, scope: ClientSessionScope): string {
  const separator = path.includes('?') ? '&' : '?'
  return `${path}${separator}${scopeQueryString(scope)}`
}

export function parseSessionScopeFromParams(params: {
  organizationPublicId?: string
  projectPublicId?: string
  sessionHash?: string
}): ClientSessionScope | null {
  const organizationPublicId = params.organizationPublicId?.trim()
  const projectPublicId = params.projectPublicId?.trim()
  const sessionHash = params.sessionHash?.trim()
  if (!organizationPublicId || !projectPublicId || !sessionHash) {
    return null
  }
  return canonicalSessionScope({ organizationPublicId, projectPublicId, sessionHash })
}

export type AuthScopePayload = {
  organization?: { public_id: string }
  project?: { project_id: string }
  chat_session?: { chat_hash?: string | null; session_hash: string; project_id?: string }
  default_route?: string
}

export function scopeFromRoute(route: string): ClientSessionScope | null {
  const match = route.match(
    /^\/o\/([^/]+)\/p\/([^/]+)\/session\/([^/?#]+)(?:\/[^/?#]+)?/,
  ) ?? route.match(
    /^\/o\/([^/]+)\/p\/([^/]+)\/(?:chat|sessions|s)\/([^/?#]+)/,
  )
  if (!match) return null
  return canonicalSessionScope({
    organizationPublicId: decodeURIComponent(match[1]),
    projectPublicId: decodeURIComponent(match[2]),
    sessionHash: decodeURIComponent(match[3]),
  })
}

export function scopeFromAuthPayload(payload: AuthScopePayload): ClientSessionScope | null {
  const organizationPublicId = payload.organization?.public_id?.trim()
  const projectPublicId = (
    payload.project?.project_id ?? payload.chat_session?.project_id
  )?.trim()
  const sessionHash = payload.chat_session?.session_hash?.trim()
  if (organizationPublicId && projectPublicId && sessionHash) {
    return canonicalSessionScope({ organizationPublicId, projectPublicId, sessionHash })
  }
  return payload.default_route ? scopeFromRoute(payload.default_route) : null
}

export function scopesMatch(left: ClientSessionScope, right: ClientSessionScope): boolean {
  const a = canonicalSessionScope(left)
  const b = canonicalSessionScope(right)
  return (
    a.organizationPublicId === b.organizationPublicId
    && a.projectPublicId === b.projectPublicId
    && a.sessionHash === b.sessionHash
  )
}

export function storeSessionScope(_scope: ClientSessionScope) {
  return undefined
}

export function getStoredSessionScope(): ClientSessionScope | null {
  return null
}

export function clearSessionScope() {
  return undefined
}

export function persistSessionScopeFromAuth(payload: AuthScopePayload) {
  return scopeFromAuthPayload(payload)
}

export function sessionRouteSegments(scope: ClientSessionScope) {
  return {
    organizationPublicId: organizationUrlSegment(scope.organizationPublicId),
    projectPublicId: projectUrlSegment(scope.projectPublicId),
    sessionHash: sessionUrlSegment(scope.sessionHash),
  }
}
