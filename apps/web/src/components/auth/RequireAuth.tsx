import { Navigate, Outlet, useLocation } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { WorkspaceSearchHost } from '@/components/search/WorkspaceSearchHost'
import { Spinner } from '@/components/ui/spinner'
import { APP_ROUTES } from '@/lib/app-routes'

/**
 * Authenticated app shell gate. Session validity is decided server-side by the
 * single account probe in AuthProvider.
 */
export function RequireAuth() {
  const location = useLocation()
  const { isAuthenticated, isSessionChecking } = useAuth()

  if (isSessionChecking) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <Spinner aria-label="Checking session" className="size-5 text-muted-foreground" />
      </div>
    )
  }

  if (!isAuthenticated) {
    const next = encodeURIComponent(location.pathname + location.search + location.hash)
    return <Navigate to={`${APP_ROUTES.login}?next=${next}`} replace />
  }

  return (
    <>
      <Outlet />
      <WorkspaceSearchHost />
    </>
  )
}
