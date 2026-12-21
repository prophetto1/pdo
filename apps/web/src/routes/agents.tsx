import { useEffect } from 'react'
import { Navigate, useLocation, useParams, useSearchParams } from 'react-router'

import { HostedRoster } from '@/components/agents/HostedAgents'
import { AgentCustomizationsBrowser } from '@/components/workbench/AgentCustomizationsBrowser'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageSection } from '@/components/layout/PageLayout'
import {
  resolveAgentCustomizationSection,
  type ProjectCustomizationSection,
} from '@/lib/agent-customizations-route'
import { Sheet } from '@/components/layout/Sheet'
import { APP_ROUTES } from '@/lib/app-routes'
import { resolveRosterView } from '@/routes/agents-view-data'

/** A working folder never changes which agent definitions a project owns. */
export default function AgentsRosterPage() {
  const { organizationPublicId, projectPublicId } = useParams<{
    organizationPublicId?: string
    projectPublicId?: string
  }>()
  const organizationId = organizationPublicId?.trim()
  const projectId = projectPublicId?.trim()
  const { hash } = useLocation()
  useEffect(() => {
    if (hash === '#agents-customizations-heading') {
      document.getElementById('agents-customizations-heading')?.focus()
    }
  }, [hash, organizationId, projectId])
  const [searchParams, setSearchParams] = useSearchParams()
  const view = resolveRosterView(searchParams.get('view'))
  const section = resolveAgentCustomizationSection(searchParams.get('customizations'))
  const showSettings = searchParams.has('customizations') || hash === '#agents-customizations-heading'
  const handleSectionChange = (next: ProjectCustomizationSection) => {
    const params = new URLSearchParams(searchParams)
    params.set('customizations', next)
    setSearchParams(params, { replace: true })
  }
  const handleViewChange = (next: string | string[]) => {
    const value = Array.isArray(next) ? next[next.length - 1] : next
    if (value !== 'grid' && value !== 'list') return
    const params = new URLSearchParams(searchParams)
    if (value === 'grid') {
      params.delete('view')
    } else {
      params.set('view', value)
    }
    setSearchParams(params, { replace: true })
  }
  const [query, setQuery] = useQueryState()
  if (!organizationId || !projectId) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }

  return (
    <AppShell stageVariant="workbench-columns">
      <Sheet className="min-h-0 min-w-0 flex-1">
        <div className="min-h-0 flex-1 overflow-y-auto">
          <PageFrame pageId="agents">
            {!showSettings ? (
              <HostedRoster scope={{ organizationPublicId: organizationId, projectPublicId: projectId }}
                view={view} onViewChange={handleViewChange} query={query} setQuery={setQuery} />
            ) : <PageSection className="grid gap-4" aria-labelledby="agents-customizations-heading">
              <div className="flex items-end justify-between">
                <div>
                  <h1
                    id="agents-customizations-heading"
                    tabIndex={-1}
                    className="font-medium text-lg"
                  >
                    {section === 'skills' ? 'Skills' : 'Project settings'}
                  </h1>
                </div>
              </div>
              <div className="h-[min(720px,70dvh)] overflow-hidden rounded-[10px] border border-border bg-card/40">
                <AgentCustomizationsBrowser
                  navigation={section === 'skills' ? 'section' : 'settings'}
                  onSectionChange={handleSectionChange}
                  organizationPublicId={organizationId}
                  projectPublicId={projectId}
                  section={section}
                />
              </div>
            </PageSection>}
          </PageFrame>
        </div>
      </Sheet>
    </AppShell>
  )
}

function useQueryState(): [string, (value: string) => void] {
  const [searchParams, setSearchParams] = useSearchParams()
  const value = searchParams.get('q') ?? ''
  const setValue = (next: string) => {
    const params = new URLSearchParams(searchParams)
    if (next) {
      params.set('q', next)
    } else {
      params.delete('q')
    }
    setSearchParams(params, { replace: true })
  }
  return [value, setValue]
}
