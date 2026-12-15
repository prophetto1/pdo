import { AiCatalogSettings } from '@/components/organization-settings/AiCatalogSettings'
import type { AiConfigurationLinks } from '@/components/organization-settings/ai-configuration-links'
import { HarnessSettings } from '@/components/organization-settings/HarnessSettings'
import { OrganizationSettingsOverview } from '@/components/organization-settings/OrganizationSettingsOverview'
import { ServiceRolesSettings } from '@/components/organization-settings/ServiceRolesSettings'
import { VoiceSettings } from '@/components/organization-settings/VoiceSettings'
import { ADMIN_AI_ROUTES, aiSettingsHref } from '@/lib/admin-ai-routes'
import { useAdminAiScope } from '@/routes/admin-ai-context'

function useAiConfigurationLinks(): AiConfigurationLinks {
  const { origin, hrefFor } = useAdminAiScope()
  const link = hrefFor ?? ((href: string) => aiSettingsHref(href, origin))
  return {
    catalog: link(ADMIN_AI_ROUTES.catalog),
    harnesses: link(ADMIN_AI_ROUTES.harnesses),
    overview: link(ADMIN_AI_ROUTES.overview),
    serviceRoles: link(ADMIN_AI_ROUTES.serviceRoles),
    voiceLibrary: link(ADMIN_AI_ROUTES.voiceLibrary),
  }
}

export function AdminAiOverviewPage() {
  const { organizationPublicId, project } = useAdminAiScope()
  const links = useAiConfigurationLinks()
  return (
    <OrganizationSettingsOverview
      links={links}
      organizationPublicId={organizationPublicId}
      project={project}
    />
  )
}

export function AdminAiCatalogPage() {
  const { organizationPublicId } = useAdminAiScope()
  return <AiCatalogSettings organizationPublicId={organizationPublicId} />
}

export function AdminAiHarnessesPage() {
  const { organizationPublicId, project, retryProject } = useAdminAiScope()
  const links = useAiConfigurationLinks()
  return (
    <HarnessSettings
      links={links}
      organizationPublicId={organizationPublicId}
      project={project}
      retryProject={retryProject}
    />
  )
}

export function AdminAiServiceRolesPage() {
  const { organizationPublicId } = useAdminAiScope()
  return <ServiceRolesSettings organizationPublicId={organizationPublicId} />
}

export function AdminAiVoiceLibraryPage() {
  const { organizationPublicId } = useAdminAiScope()
  const links = useAiConfigurationLinks()
  return (
    <VoiceSettings
      links={links}
      organizationPublicId={organizationPublicId}
    />
  )
}
