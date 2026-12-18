import {
  organizationHomeRoute,
  organizationProjectCreateRoute,
  organizationProjectsRoute,
} from '@/lib/app-routes'

export function legacyHomeDestination({
  organizationPublicId,
  search,
}: {
  organizationPublicId: string
  search: string
}) {
  const params = new URLSearchParams(search)
  if (params.get('new') === 'project') {
    return organizationProjectCreateRoute({ organizationPublicId })
  }

  const attach = params.get('attach')?.trim()
  if (attach) {
    const next = new URLSearchParams({ attach })
    return (
      organizationProjectsRoute({ organizationPublicId })
      + '?'
      + next.toString()
    )
  }

  return organizationHomeRoute({ organizationPublicId })
}
