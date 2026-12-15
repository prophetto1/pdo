export type PlatformOperatorAccess = {
  allowed: true
  email: string
  scope: 'local-runtime'
}

export function normalizePrincipalEmail(value: string | null | undefined) {
  return value?.trim().toLowerCase() ?? ''
}

export function platformOperatorAccessForPrincipal(
  value: unknown,
  principalEmail: string | null | undefined,
): PlatformOperatorAccess | null {
  const normalizedPrincipal = normalizePrincipalEmail(principalEmail)
  if (!normalizedPrincipal || !value || typeof value !== 'object') return null

  const candidate = value as Record<string, unknown>
  if (
    candidate.allowed !== true
    || (candidate.scope !== 'local-runtime' && candidate.scope !== 'platform-operator')
    || typeof candidate.email !== 'string'
    || normalizePrincipalEmail(candidate.email) !== normalizedPrincipal
  ) {
    return null
  }

  return {
    allowed: true,
    email: candidate.email,
    scope: 'local-runtime',
  }
}
