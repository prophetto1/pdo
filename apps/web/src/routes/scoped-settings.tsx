import { type FormEvent, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { InformationPanel, InformationRow } from '@/components/layout/InformationPanel'
import { PageFrame, PageHeader } from '@/components/layout/PageLayout'
import { PdoContextSidebar } from '@/components/layout/PdoContextSidebar'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import {
  organizationProjectsRoute,
  organizationSettingsAiCatalogRoute,
  organizationSettingsHarnessesRoute,
  projectAgentsRoute,
} from '@/lib/app-routes'
import { projectThreadReturn, withThreadReturn } from '@/lib/project-context-navigation'
import { listProjects, projectLocationLabel, renameProject, type Project, type ProjectList } from '@/lib/projects-client'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import { canonicalOrganizationPublicId, canonicalProjectPublicId } from '@/lib/route-segments'
import { listUserOrganizations } from '@/lib/user-api'

function SettingsError({ children }: { children: string }) {
  return <Alert variant="destructive"><AlertDescription>{children}</AlertDescription></Alert>
}

export function OrganizationSettingsPage() {
  const { organizationPublicId = '' } = useParams()
  const { account } = useAuth()
  const organizationId = canonicalOrganizationPublicId(organizationPublicId)
  const membership = useQuery({
    queryKey: ['user', 'organizations', account?.user.id],
    queryFn: ({ signal }) => listUserOrganizations(signal),
    enabled: Boolean(account && organizationId),
    ...QUERY_POLICY.default,
  })
  const organization = membership.data?.organizations.find(
    (item) => canonicalOrganizationPublicId(item.public_id) === organizationId,
  )
  const scope = { organizationPublicId: organizationId }
  const activeOrganization = canonicalOrganizationPublicId(account?.organization?.public_id ?? '') === organizationId

  return (
    <AppShell>
      <ScrollArea className="min-h-0 min-w-0 flex-1">
        <PageFrame pageId="organization-settings">
          <PageHeader
            title="Organization settings"
            description={organization?.name}
            actions={organization ? <Button asChild variant="outline"><Link to={organizationProjectsRoute(scope)}>Projects</Link></Button> : undefined}
          />
          {membership.isPending ? <p role="status" className="text-sm text-muted-foreground">Loading organization settings…</p> : null}
          {membership.isError ? <SettingsError>Organization settings could not be loaded.</SettingsError> : null}
          {membership.isSuccess && !organization ? <SettingsError>Organization settings are unavailable for this account.</SettingsError> : null}
          {organization ? <>
            <InformationPanel title="General">
              <InformationRow label="Organization name"><span className="break-all text-sm">{organization.name}</span></InformationRow>
              <InformationRow label="Your role"><span className="text-sm capitalize">{organization.role}</span></InformationRow>
            </InformationPanel>
            {activeOrganization ? <InformationPanel title="Shared setup">
              <InformationRow label="Models & connections">
                <Button asChild variant="outline" size="sm"><Link to={organizationSettingsAiCatalogRoute(scope)}>Manage models & connections</Link></Button>
              </InformationRow>
              <InformationRow label="Runtimes">
                <Button asChild variant="outline" size="sm"><Link to={organizationSettingsHarnessesRoute(scope)}>Manage runtimes</Link></Button>
              </InformationRow>
            </InformationPanel> : null}
          </> : null}
        </PageFrame>
      </ScrollArea>
    </AppShell>
  )
}

export function ProjectSettingsPage() {
  const { organizationPublicId = '', projectPublicId = '' } = useParams()
  const scope = {
    organizationPublicId: canonicalOrganizationPublicId(organizationPublicId),
    projectPublicId: canonicalProjectPublicId(projectPublicId),
  }
  const { pathname, search } = useLocation()
  const projects = useQuery({
    queryKey: QUERY_KEYS.organization.projects(scope.organizationPublicId),
    queryFn: () => listProjects(scope.organizationPublicId),
    enabled: Boolean(scope.organizationPublicId && scope.projectPublicId),
    ...QUERY_POLICY.default,
  })
  const project = projects.data?.items.find((item) => item.membership_role
    && canonicalProjectPublicId(item.project_id) === scope.projectPublicId)
  const customizationsHref = withThreadReturn(
    `${projectAgentsRoute(scope)}?customizations=overview`,
    projectThreadReturn(scope, pathname, search),
  )

  return (
    <AppShell rail={<PdoContextSidebar scope={scope} page="settings" />}>
      <ScrollArea className="min-h-0 min-w-0 flex-1">
        <PageFrame pageId="project-settings">
          <PageHeader title="Project settings" description={project?.name} />
          {projects.isPending ? <p role="status" className="text-sm text-muted-foreground">Loading project settings…</p> : null}
          {projects.isError ? <SettingsError>Project settings could not be loaded.</SettingsError> : null}
          {projects.isSuccess && !project ? <SettingsError>Project settings are unavailable for this account.</SettingsError> : null}
          {project ? <>
            <ProjectGeneralForm key={`${scope.organizationPublicId}/${project.project_id}`} organizationId={scope.organizationPublicId} project={project} />
            <InformationPanel title="Agents">
              <InformationRow label="Agent customizations">
                <Button asChild size="sm" variant="outline"><Link to={customizationsHref}>Open agent customizations</Link></Button>
              </InformationRow>
            </InformationPanel>
          </> : null}
        </PageFrame>
      </ScrollArea>
    </AppShell>
  )
}

function ProjectGeneralForm({ organizationId, project }: { organizationId: string; project: Project }) {
  const queryClient = useQueryClient()
  const queryKey = QUERY_KEYS.organization.projects(organizationId)
  const [draft, setDraft] = useState<string | null>(null)
  const editable = project.membership_role === 'owner' || project.membership_role === 'editor'
  const name = draft ?? project.name
  const save = useMutation({
    mutationFn: (value: string) => renameProject(organizationId, project.project_id, { name: value }),
    onSuccess: (updated) => {
      queryClient.setQueryData<ProjectList>(queryKey, (current) => current && ({
        items: current.items.map((item) => item.project_id === project.project_id
          ? { ...item, name: updated.name, updated_at: updated.updated_at }
          : item),
      }))
      setDraft(null)
      void queryClient.invalidateQueries({ queryKey })
    },
  })
  const canSubmit = editable && !save.isPending && Boolean(name.trim()) && name.trim() !== project.name

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (canSubmit) save.mutate(name.trim())
  }

  return (
    <form aria-label="Project general settings" className="grid min-w-0 gap-3" onSubmit={submit}>
      <InformationPanel title="General">
        <InformationRow label="Project name">
          <Input aria-label="Project name" className="w-full sm:w-72" maxLength={160} required readOnly={!editable} disabled={save.isPending}
            value={name} onChange={(event) => { setDraft(event.target.value); if (save.isError || save.isSuccess) save.reset() }} />
        </InformationRow>
        {project.description ? <InformationRow label="Description"><span className="max-w-sm break-all text-sm">{project.description}</span></InformationRow> : null}
        {project.goals ? <InformationRow label="Goals"><span className="max-w-sm break-all text-sm">{project.goals}</span></InformationRow> : null}
        <InformationRow label="Location"><span className="text-sm">{projectLocationLabel(project)}</span></InformationRow>
        {editable ? <div className="flex flex-wrap items-center justify-end gap-3 px-5 py-3">
          {save.isSuccess ? <span role="status" className="text-sm text-muted-foreground">Project name saved.</span> : null}
          <Button type="submit" size="sm" disabled={!canSubmit}>{save.isPending ? 'Saving…' : 'Save changes'}</Button>
        </div> : null}
      </InformationPanel>
      {save.isError ? <SettingsError>{save.error.message}</SettingsError> : null}
    </form>
  )
}
