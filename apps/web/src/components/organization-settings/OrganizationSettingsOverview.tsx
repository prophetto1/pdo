import { useQuery } from '@tanstack/react-query'
import { ArrowRight, Boxes, LibraryBig, Mic2, Workflow } from 'lucide-react'
import { Link } from 'react-router'

import {
  listAllProviderCatalog,
  listAllProviderConnections,
} from '@/components/organization-settings/organization-ai-catalog-data'
import type { AiConfigurationLinks } from '@/components/organization-settings/ai-configuration-links'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { ScrollArea } from '@/components/ui/scroll-area'
import { PageFrame, PageHeader } from '@/components/layout/PageLayout'
import { useAuth } from '@/components/auth/AuthProvider'
import { useVoiceProfiles } from '@/hooks/use-organization-voice'
import { useServiceRoles } from '@/hooks/use-service-roles'
import { settingsReadState, settingsStateLabel, type AiSettingsProject } from '@/hooks/use-ai-settings-project'
import { useHarnessCatalog } from '@/lib/harness-catalog-api'
import { errorMessage } from '@/lib/pdo-api'

function metricValue(state: AiSettingsProject['state'], value: number) {
  return state === 'ready' ? String(value) : settingsStateLabel[state]
}

export function OrganizationSettingsOverview({
  links,
  organizationPublicId,
  project,
}: {
  links: AiConfigurationLinks
  organizationPublicId: string
  project: AiSettingsProject
}) {
  const { account } = useAuth()
  const providers = useQuery({
    queryKey: ['organization-ai', organizationPublicId, 'complete-provider-catalog', account?.user.id],
    queryFn: () => listAllProviderCatalog(organizationPublicId),
    staleTime: 60_000,
  })
  const connections = useQuery({
    queryKey: ['organization-ai', organizationPublicId, 'complete-provider-connections', account?.user.id],
    queryFn: () => listAllProviderConnections(organizationPublicId),
    staleTime: 30_000,
  })
  const roles = useServiceRoles(organizationPublicId)
  const voices = useVoiceProfiles(organizationPublicId)
  const harnesses = useHarnessCatalog(organizationPublicId, project.state === 'ready' ? project.publicId : undefined)
  const harnessState = settingsReadState(harnesses)
  const connectionsState = settingsReadState(connections)
  const rolesState = settingsReadState(roles)
  const voicesState = settingsReadState(voices)

  const providerRows = providers.data ?? []
  const connectionRows = connections.data ?? []
  const roleRows = roles.data?.items ?? []
  const voiceRows = voices.data?.items ?? []
  const harnessRows = harnesses.data?.items ?? []
  const readyRoleCount = roleRows.filter((role) => role.resolution.eligible).length
  const connectedCount = connectionRows.filter((connection) => (
    connection.enabled && connection.status === 'connected'
  )).length
  const verifiedVoiceCount = voiceRows.filter((profile) => profile.verified).length
  const availableHarnessCount = harnessRows.filter((harness) => harness.enabled).length
  const failures = [
    providers.error,
    connections.error,
    roles.error,
    voices.error,
    harnesses.error,
  ].filter(Boolean)

  const metrics = [
    {
      id: 'providers',
      label: 'Providers',
      value: metricValue(settingsReadState(providers), providerRows.length),
      meta: connectionsState === 'ready' ? `${connectedCount} ready connection${connectedCount === 1 ? '' : 's'}` : `Connections: ${settingsStateLabel[connectionsState]}`,
    },
    {
      id: 'connections',
      label: 'Connections',
      value: metricValue(connectionsState, connectionRows.length),
      meta: 'organization-scoped credentials and runtimes',
    },
    {
      id: 'harnesses',
      label: 'Provider and harness choices',
      value: metricValue(harnessState, harnessRows.length),
      meta: harnessState === 'ready' && project.state === 'ready'
        ? `${availableHarnessCount} selected in ${project.name}`
        : `${availableHarnessCount} shared with projects`,
    },
    {
      id: 'service-roles',
      label: 'Service Roles',
      value: metricValue(rolesState, roleRows.length),
      meta: rolesState === 'ready' ? `${readyRoleCount} resolved and eligible` : 'Organization service assignments',
    },
    {
      id: 'voice-profiles',
      label: 'Voice Profiles',
      value: metricValue(voicesState, voiceRows.length),
      meta: voicesState === 'ready' ? `${verifiedVoiceCount} verified` : 'Organization voice verification',
    },
  ]

  const libraries = [
    {
      description: 'Every provider, connection, and exact LLM/STT/TTS target in a provider master-detail workspace.',
      href: links.catalog,
      icon: LibraryBig,
      label: 'AI Catalog',
      scope: 'Catalog and policy',
    },
    {
      description: 'Share providers and harnesses with projects and choose which ones each project uses.',
      href: links.harnesses,
      icon: Boxes,
      label: 'Harness',
      scope: 'Organization and project',
    },
    {
      description: 'Fixed PDO responsibilities and their exact enabled, verified provider-target assignments.',
      href: links.serviceRoles,
      icon: Workflow,
      label: 'Service Roles',
      scope: 'Responsibility binding',
    },
    {
      description: 'Reusable organization Voice Profiles and their governed behavior and verification state.',
      href: links.voiceLibrary,
      icon: Mic2,
      label: 'Voice Library',
      scope: 'Organization library',
    },
  ]

  return (
    <section className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden" data-testid="organization-settings-overview">
      <ScrollArea className="min-h-0 flex-1">
        <PageFrame pageId="admin-overview" as="div">
          <PageHeader
            title="Governed AI configuration"
            description="Catalog, Harness, Service Roles, and Voice remain independent libraries. A durable agent’s identity and memory do not change when one of these selections changes."
            actions={<Button asChild size="sm">
              <Link to={links.serviceRoles}>
                Review Service Roles <ArrowRight aria-hidden="true" />
              </Link>
            </Button>}
          />

          <Alert>
            <AlertTitle className="flex flex-wrap items-center gap-2">
              One local organization control plane
              <Badge variant="outline">{organizationPublicId}</Badge>
            </AlertTitle>
            <AlertDescription>
              Catalog presence never implies connection readiness, target enablement, Service Role assignment, or authority to execute. PDO records those as separate states.
            </AlertDescription>
          </Alert>

          {failures.length > 0 ? (
            <Alert variant="destructive">
              <AlertTitle>Some configuration facts are unavailable</AlertTitle>
              <AlertDescription>
                {failures.map((failure) => errorMessage(failure)).join(' ')}
              </AlertDescription>
            </Alert>
          ) : null}

          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
            {metrics.map((metric) => (
              <Card
                className="min-h-28"
                data-overview-metric={metric.id}
                key={metric.label}
              >
                <CardHeader>
                  <CardTitle className="text-[10px] uppercase tracking-[0.1em] text-muted-foreground">
                    {metric.label}
                  </CardTitle>
                </CardHeader>
                <CardContent>
                  <p className="font-mono text-2xl font-semibold tabular-nums">{metric.value}</p>
                  <p className="mt-1 text-xs leading-5 text-muted-foreground">{metric.meta}</p>
                </CardContent>
              </Card>
            ))}
          </div>

          <section aria-labelledby="configuration-libraries-title">
            <div className="mb-3">
              <h2 className="text-sm font-semibold" id="configuration-libraries-title">Configuration libraries</h2>
              <p className="mt-1 text-xs text-muted-foreground">
                Each surface owns one decision; Service Roles consume only what the current API contract supports.
              </p>
            </div>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
              {libraries.map(({ description, href, icon: Icon, label, scope }, index) => (
                <Card key={label}>
                  <CardHeader>
                    <CardTitle className="flex items-center gap-2 text-sm">
                      <span className="font-mono text-[10px] text-muted-foreground">
                        {String(index + 1).padStart(2, '0')}
                      </span>
                      <Icon aria-hidden="true" className="size-4" />
                      {label}
                    </CardTitle>
                    <CardDescription>{description}</CardDescription>
                    <CardAction><Badge variant="outline">{scope}</Badge></CardAction>
                  </CardHeader>
                  <CardFooter className="border-t border-border/70">
                    <Button asChild size="sm" variant="ghost">
                      <Link to={href}>Open {label}</Link>
                    </Button>
                  </CardFooter>
                </Card>
              ))}
            </div>
          </section>

          <Alert>
            <AlertTitle>Current contract boundary</AlertTitle>
            <AlertDescription>
              PDO’s Service Role API currently binds exact provider targets and connections. It does not yet publish Harness, tool, reusable Voice Profile, or memory-policy fields on the same assignment record, so this frontend does not fabricate those selectors.
            </AlertDescription>
          </Alert>
        </PageFrame>
      </ScrollArea>
    </section>
  )
}
