const LEGACY_ORGANIZATION_PREFIX = 'wsp_'
const LEGACY_SESSION_PREFIX = 'sess_'

export function canonicalOrganizationPublicId(publicId: string) {
  const normalized = publicId.trim()
  return normalized.startsWith(LEGACY_ORGANIZATION_PREFIX)
    ? normalized.slice(LEGACY_ORGANIZATION_PREFIX.length)
    : normalized
}

export function canonicalProjectPublicId(publicId: string) {
  return publicId.trim().toLowerCase()
}

export function canonicalSessionHash(sessionHash: string) {
  const normalized = sessionHash.trim()
  return normalized.startsWith(LEGACY_SESSION_PREFIX)
    ? normalized.slice(LEGACY_SESSION_PREFIX.length)
    : normalized
}

export function organizationUrlSegment(publicId: string) {
  return canonicalOrganizationPublicId(publicId)
}

export function projectUrlSegment(publicId: string) {
  return canonicalProjectPublicId(publicId)
}

export function sessionUrlSegment(sessionHash: string) {
  return canonicalSessionHash(sessionHash)
}
