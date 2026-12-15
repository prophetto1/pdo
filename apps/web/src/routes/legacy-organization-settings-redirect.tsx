import { Navigate, useLocation, useParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { APP_ROUTES } from '@/lib/app-routes'
import { canonicalOrganizationPublicId } from '@/lib/route-segments'

export function LegacyOrganizationSettingsRedirect({ to }: { to: string }) {
  const { account } = useAuth()
  const location = useLocation()
  const { organizationPublicId } = useParams<{ organizationPublicId?: string }>()
  const requestedOrganizationPublicId = organizationPublicId?.trim()
  const accountOrganizationPublicId = account?.organization?.public_id?.trim()

  if (
    !requestedOrganizationPublicId
    || !accountOrganizationPublicId
    || canonicalOrganizationPublicId(requestedOrganizationPublicId)
      !== canonicalOrganizationPublicId(accountOrganizationPublicId)
  ) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }

  return (
    <Navigate
      replace
      to={{
        pathname: to,
        search: location.search,
        hash: location.hash,
      }}
    />
  )
}
