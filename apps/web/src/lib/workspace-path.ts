import { canonicalOrganizationPublicId } from './route-segments.ts'

export type OrganizationProjectPathScope = {
  organizationPublicId: string
  projectPublicId: string | null
}

export type OrganizationProjectAccountScope = {
  organizationPublicId?: string | null
  projectPublicId?: string | null
}

function decodeSegment(value: string) {
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

export function currentOrganizationProjectScopeFromPath(
  pathname: string,
): OrganizationProjectPathScope | null {
  const [, root, organizationPublicId, projectMarker, projectPublicId] = pathname.split('/')
  if (!organizationPublicId || (root !== 'o' && root !== 'w')) return null

  return {
    organizationPublicId: decodeSegment(organizationPublicId),
    projectPublicId:
      root === 'o' && projectMarker === 'p' && projectPublicId
        ? decodeSegment(projectPublicId)
        : null,
  }
}

/**
 * Resolve one atomic organization/project pair for global navigation and search.
 * An organization-only URL may inherit the account project only when both
 * organization identifiers refer to the same organization.
 */
export function organizationProjectScopeForPathAndAccount(
  pathname: string,
  accountScope: OrganizationProjectAccountScope,
): OrganizationProjectPathScope | null {
  const pathScope = currentOrganizationProjectScopeFromPath(pathname)
  const accountOrganizationPublicId = accountScope.organizationPublicId?.trim() || null
  const accountProjectPublicId = accountScope.projectPublicId?.trim() || null

  if (!pathScope) {
    return accountOrganizationPublicId
      ? {
          organizationPublicId: accountOrganizationPublicId,
          projectPublicId: accountProjectPublicId,
        }
      : null
  }

  if (pathScope.projectPublicId) return pathScope

  const accountMatchesPath = accountOrganizationPublicId
    && canonicalOrganizationPublicId(accountOrganizationPublicId)
      === canonicalOrganizationPublicId(pathScope.organizationPublicId)

  return {
    organizationPublicId: pathScope.organizationPublicId,
    projectPublicId: accountMatchesPath ? accountProjectPublicId : null,
  }
}

/** @deprecated Use currentOrganizationProjectScopeFromPath for project-aware routing. */
export function currentWorkspacePublicIdFromPath(pathname: string): string | null {
  return currentOrganizationProjectScopeFromPath(pathname)?.organizationPublicId ?? null
}
