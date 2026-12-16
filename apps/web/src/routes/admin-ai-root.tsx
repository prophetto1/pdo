import { Navigate, Outlet, useLocation, useMatch } from 'react-router'

import { AdminAiAccessState } from '@/components/admin-ai/AdminAiAccessState'
import { AdminAiSettingsLayout } from '@/components/admin-ai/AdminAiSettingsLayout'
import { useAuth } from '@/components/auth/AuthProvider'
import { usePlatformOperatorAccess } from '@/hooks/use-platform-operator-access'
import { useAiSettingsProject } from '@/hooks/use-ai-settings-project'
import { ADMIN_AI_ROUTES, aiSettingsHref, isAdminAiIndex, readAiSettingsOrigin } from '@/lib/admin-ai-routes'
import { APP_ROUTES } from '@/lib/app-routes'
import { platformOperatorAccessForPrincipal } from '@/lib/platform-operator-access'
import { canonicalOrganizationPublicId } from '@/lib/route-segments'
import { AdminAiContext, type AdminAiScope } from '@/routes/admin-ai-context'

export default function AdminAiRootPage() {
  // Only the exact catalog route is independent of machine permissions.
  const hostedCatalog = Boolean(useMatch({ path: ADMIN_AI_ROUTES.harnesses, end: true }))
  const access = usePlatformOperatorAccess(!hostedCatalog)
  const { account, isAccountLoading, isSessionChecking, isAuthenticated } = useAuth()
  const { pathname, search } = useLocation()
  const organization = account?.organization
  const organizationPublicId = organization?.public_id?.trim()
  const requestedOrigin = readAiSettingsOrigin(search)
  const origin = requestedOrigin && organizationPublicId
    && requestedOrigin.organizationPublicId === canonicalOrganizationPublicId(organizationPublicId)
    ? requestedOrigin : null
  const { project, retryProject } = useAiSettingsProject(
    origin?.organizationPublicId, origin?.projectPublicId,
    new URLSearchParams(search).has('from') && !origin,
  )
  const returnOrigin = origin?.kind === 'projects' || project.state === 'ready' ? origin : null

  if (hostedCatalog && (isAccountLoading || isSessionChecking)) {
    return <p role="status">Loading workspace…</p>
  }
  if (!hostedCatalog && (access.isPending || access.isFetching || isAccountLoading)) {
    return <AdminAiAccessState kind="checking" />
  }

  if (!hostedCatalog && access.isError) {
    return (
      <AdminAiAccessState
        kind="error"
        origin={returnOrigin}
        onRetry={() => {
          void access.refetch()
        }}
      />
    )
  }

  const verifiedAccess = platformOperatorAccessForPrincipal(
    access.data,
    account?.user.email,
  )
  if (!hostedCatalog && (
    !verifiedAccess
    || verifiedAccess.allowed !== true
    || verifiedAccess.scope !== 'local-runtime'
  )) {
    return <AdminAiAccessState kind="denied" origin={returnOrigin} />
  }

  if (!isAuthenticated || !organization || !organizationPublicId) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }
  if (origin && isAdminAiIndex(pathname)) {
    return <Navigate replace to={aiSettingsHref(ADMIN_AI_ROUTES.overview, origin)} />
  }

  const scope: AdminAiScope = {
    organizationName: organization.name?.trim() || 'Organization',
    organizationPublicId,
    project,
    origin,
    retryProject: () => { void retryProject() },
  }

  return (
    <AdminAiContext.Provider value={scope}>
      <AdminAiSettingsLayout>
        <Outlet context={scope} />
      </AdminAiSettingsLayout>
    </AdminAiContext.Provider>
  )
}
