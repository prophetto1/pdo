import { Navigate, useLocation, useParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { APP_ROUTES, organizationSettingsHarnessesRoute, organizationSettingsRoute } from '@/lib/app-routes'
import { canonicalOrganizationPublicId } from '@/lib/route-segments'

/** Bookmarks can only return to the signed-in organization. Old tools never mount. */
export function LegacyOrganizationSettingsRedirect() {
  const { account, isAuthenticated, isAccountLoading, isSessionChecking } = useAuth()
  const { pathname, search } = useLocation()
  const { organizationPublicId: requested } = useParams()
  const organizationPublicId = account?.organization?.public_id?.trim()
  if (isAccountLoading || isSessionChecking) return <p role="status">Loading organization…</p>
  if (!isAuthenticated || !organizationPublicId || (requested !== undefined
    && canonicalOrganizationPublicId(requested) !== canonicalOrganizationPublicId(organizationPublicId))) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }
  const scope = { organizationPublicId }
  if (pathname.replace(/\/+$/, '').toLowerCase() === '/admin/ai/harnesses') {
    return <Navigate replace to={{ pathname: organizationSettingsHarnessesRoute(scope), search }} />
  }
  return <Navigate replace to={organizationSettingsRoute(scope)} />
}
