/**
 * Skill detail dialog.
 *
 * Port of OpenAgents `workspace/frontend/components/skills/skill-detail-dialog.tsx`,
 * `skill-facts.tsx` and `skill-agent-installs.tsx` (Apache-2.0, commit
 * 4d8890c382ae0951ee29090ace8d292232099a3c). Same shape as the donor: a header
 * with the logo, name, description and tags, then the body in donor order —
 * "Add to agent" first, the details card second, version history last.
 *
 * Absent by design, because PDO has no public registry and no upstream packages:
 * author, namespace, license, source repo, "compatible with", the CLI install
 * block, publish, fork and unlist. The donor renders those rows because its
 * catalogue is a registry; inventing placeholder values would be worse than
 * omitting them.
 *
 * Wording: the donor reports "Installed" because its launcher writes the skill
 * into the agent's skills directory and reports back. PDO records an assignment
 * row and writes nothing yet, so this dialog says "Assigned".
 *
 * Roster: a hosted browser uses the cloud roster (GET …/agent-definitions/builds).
 * On a loopback PDO origin the project registry's working_location decides: a
 * Cloud project keeps the cloud roster; a working-folder-backed project keeps the
 * repository roster (GET …/agent-definitions) and its loopback guard untouched.
 */
import { useQuery } from '@tanstack/react-query'
import { Check, FileText } from 'lucide-react'
import { useState, type ReactNode } from 'react'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Avatar, AvatarFallback } from '@/components/ui/avatar'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Item, ItemActions, ItemContent, ItemGroup, ItemMedia, ItemTitle } from '@/components/ui/item'
import { Skeleton } from '@/components/ui/skeleton'
import {
  useAssignProjectSkill,
  useProjectSkillDetail,
  useProjectSkillVersions,
  useUnassignProjectSkill,
} from '@/hooks/use-project-skills'
import { hostedAgentPages, useAgentRoster } from '@/lib/agent-builds-api'
import { listAgentDefinitions } from '@/lib/agent-definitions-api'
import { errorMessage } from '@/lib/pdo-api'
import { listProjects, type Project } from '@/lib/projects-client'
import { QUERY_KEYS } from '@/lib/query-policy'
import { canonicalProjectPublicId } from '@/lib/route-segments'
import type { ProjectSkill, ProjectSkillInstallation } from '@/lib/project-skills-api'

import { ProjectSkillLogo } from './ProjectSkillCard'

type RosterScope = { organizationPublicId: string; projectPublicId: string }

/** The small row shape the dialog renders, normalized from either roster API. */
type RosterAgent = {
  publicId: string
  name: string
  label: string
  runtime: string
}

type RosterView = {
  agents: RosterAgent[]
  canManage: boolean
  pending: boolean
  error: unknown
  retry: () => void
}

function hostedRuntime(harnessId: string, provider: string | null | undefined): string {
  const trimmed = (provider ?? '').trim()
  return !trimmed || trimmed === 'harness-default' ? harnessId : `${harnessId} · ${trimmed}`
}

function useHostedRoster(scope: RosterScope): RosterView {
  const roster = useAgentRoster(scope)
  return {
    agents: (roster.data?.items ?? []).map((agent) => ({
      publicId: agent.agent_id,
      name: agent.name,
      label: agent.label,
      runtime: hostedRuntime(agent.harness_id, agent.provider),
    })),
    canManage: roster.data?.can_manage ?? false,
    pending: roster.isPending,
    error: roster.isError ? roster.error : null,
    retry: () => void roster.refetch(),
  }
}

function useRepositoryRoster(scope: RosterScope): RosterView {
  const roster = useQuery({
    queryKey: ['agent-definitions', scope.organizationPublicId, scope.projectPublicId],
    queryFn: () => listAgentDefinitions(scope.organizationPublicId, scope.projectPublicId),
    staleTime: 30_000,
  })
  return {
    agents: (roster.data?.items ?? []).map((agent) => ({
      publicId: agent.public_id,
      name: agent.name,
      label: agent.label,
      runtime: agent.agent_type,
    })),
    canManage: true,
    pending: roster.isPending,
    error: roster.isError ? roster.error : null,
    retry: () => void roster.refetch(),
  }
}

function HostedRoster({ scope, children }: { scope: RosterScope; children: (roster: RosterView) => ReactNode }) {
  const roster = useHostedRoster(scope)
  return <>{children(roster)}</>
}

function RepositoryRoster({ scope, children }: { scope: RosterScope; children: (roster: RosterView) => ReactNode }) {
  const roster = useRepositoryRoster(scope)
  return <>{children(roster)}</>
}

/** One roster query per rendered scope: cloud roster or the local repository roster. */
function RosterProvider({
  kind,
  scope,
  children,
}: {
  kind: 'cloud' | 'repository'
  scope: RosterScope
  children: (roster: RosterView) => ReactNode
}) {
  return kind === 'cloud' ? (
    <HostedRoster scope={scope}>{children}</HostedRoster>
  ) : (
    <RepositoryRoster scope={scope}>{children}</RepositoryRoster>
  )
}

function assignedVersionLabel(
  installation: ProjectSkillInstallation,
  versionNumberById: Map<string, string>,
): string {
  const version = installation.skill_version_id
    ? versionNumberById.get(installation.skill_version_id)
    : undefined
  return version ? `Assigned v${version}` : 'Assigned'
}

function projectIsWorkingFolderBacked(project: Project | undefined): boolean {
  if (!project || project.working_location === 'cloud') return false
  if (!project.local_path || !project.local_path.trim()) return false
  const status = project.pdo?.status
  return status !== 'unattached' && status !== 'unavailable'
}

export function ProjectSkillDetailDialog({
  organizationPublicId,
  projectPublicId,
  skill,
  onClose,
}: {
  organizationPublicId: string
  projectPublicId: string
  skill: ProjectSkill | null
  onClose: () => void
}) {
  return (
    <Dialog open={Boolean(skill)} onOpenChange={(open) => (open ? undefined : onClose())}>
      <DialogContent className="flex max-h-[85dvh] flex-col sm:max-w-3xl">
        {skill ? (
          <SkillDetailBody
            organizationPublicId={organizationPublicId}
            projectPublicId={projectPublicId}
            skill={skill}
            onClose={onClose}
          />
        ) : null}
      </DialogContent>
    </Dialog>
  )
}

function SkillDetailBody({
  organizationPublicId,
  projectPublicId,
  skill,
  onClose,
}: {
  organizationPublicId: string
  projectPublicId: string
  skill: ProjectSkill
  onClose: () => void
}) {
  const detail = useProjectSkillDetail(organizationPublicId, projectPublicId, skill.id)
  const versions = useProjectSkillVersions(organizationPublicId, projectPublicId, skill.id)
  const hostedBrowser = hostedAgentPages()
  const projects = useQuery({
    queryKey: QUERY_KEYS.organization.projects(organizationPublicId),
    queryFn: () => listProjects(organizationPublicId),
    enabled: !hostedBrowser,
    staleTime: 60_000,
  })
  const assign = useAssignProjectSkill(organizationPublicId, projectPublicId, skill.id)
  const unassign = useUnassignProjectSkill(organizationPublicId, projectPublicId, skill.id)
  const [pendingAgent, setPendingAgent] = useState<string | null>(null)

  const canonicalId = canonicalProjectPublicId(projectPublicId)
  const project = projects.data?.items.find(
    (item) => canonicalProjectPublicId(item.project_id) === canonicalId,
  )
  // Hosted browser: cloud roster, never a loopback legacy request. Loopback: a
  // Cloud project stays Cloud, and the repository roster serves only a project
  // that is actually working-folder-backed.
  const rosterKind: 'cloud' | 'repository' | 'pending' = hostedBrowser
    ? 'cloud'
    : projects.isPending
      ? 'pending'
      : projectIsWorkingFolderBacked(project)
        ? 'repository'
        : 'cloud'

  const installations = detail.data?.installations ?? []
  const assignedByAgent = new Map(
    installations.map((installation) => [installation.agent_public_id, installation]),
  )
  const versionNumberById = new Map(
    (versions.data?.items ?? []).map((version) => [version.id, version.version]),
  )
  const latest = detail.data?.latest_version ?? skill.latest_version
  const latestVersionId = latest?.id ?? skill.latest_version_id
  // The Add control waits for a successful detail read: pending or failed install
  // data must not look unassigned and overwrite an existing pin.
  const assignmentKnown = detail.isSuccess
  const hasVersionToAssign = Boolean(latestVersionId)
  const mutationError = assign.error ?? unassign.error

  const runAssign = (agentPublicId: string) => {
    if (!latestVersionId || !assignmentKnown) return
    setPendingAgent(agentPublicId)
    assign.mutate(
      { agent_public_id: agentPublicId, version_id: latestVersionId },
      { onSettled: () => setPendingAgent(null) },
    )
  }
  const runUnassign = (agentPublicId: string) => {
    setPendingAgent(agentPublicId)
    unassign.mutate(agentPublicId, { onSettled: () => setPendingAgent(null) })
  }

  const facts: Array<{ label: string; value: string }> = [
    { label: 'Category', value: skill.category },
    { label: 'Skill id', value: skill.slug },
    { label: 'Latest version', value: latest ? `v${latest.version}` : '—' },
    { label: 'Created', value: skill.created_at.slice(0, 10) },
  ]

  return (
    <>
      <DialogHeader className="pr-6 text-left">
        <div className="flex items-start gap-4">
          <ProjectSkillLogo size="lg" />
          <div className="flex min-w-0 flex-col gap-2">
            <DialogTitle className="break-words">{skill.name}</DialogTitle>
            <DialogDescription className="leading-relaxed">
              {skill.summary || 'No summary yet.'}
            </DialogDescription>
            {skill.tags.length > 0 ? (
              <div className="flex flex-wrap gap-1.5">
                {skill.tags.map((tag) => (
                  <Badge key={tag} variant="secondary">
                    {tag}
                  </Badge>
                ))}
              </div>
            ) : null}
          </div>
        </div>
      </DialogHeader>

      {mutationError ? (
        <Alert variant="destructive">
          <AlertTitle>Could not change the assignment</AlertTitle>
          <AlertDescription>{errorMessage(mutationError)}</AlertDescription>
        </Alert>
      ) : null}

      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto pr-1">
        {/* 1 — Add to agent, directly under the header, exactly where the donor puts it. */}
        <Card>
          <CardHeader>
            <CardTitle>Add to agent</CardTitle>
          </CardHeader>
          <CardContent>
            {detail.isError ? (
              <div className="mb-3 flex flex-col items-start gap-2">
                <Alert variant="destructive" className="w-full">
                  <AlertTitle>Could not load current assignments</AlertTitle>
                  <AlertDescription>{errorMessage(detail.error)}</AlertDescription>
                </Alert>
                <Button size="xs" variant="outline" onClick={() => void detail.refetch()}>
                  Retry assignments
                </Button>
              </div>
            ) : null}
            {rosterKind === 'pending' ? (
              <Skeleton className="h-16 w-full" />
            ) : (
              <RosterProvider kind={rosterKind} scope={{ organizationPublicId, projectPublicId }}>
                {(roster) => {
                  if (roster.pending) return <Skeleton className="h-16 w-full" />
                  if (roster.error) {
                    return (
                      <div className="flex flex-col items-start gap-2">
                        <Alert variant="destructive" className="w-full">
                          <AlertTitle>Could not load project agents</AlertTitle>
                          <AlertDescription>{errorMessage(roster.error)}</AlertDescription>
                        </Alert>
                        <Button size="xs" variant="outline" onClick={roster.retry}>
                          Retry
                        </Button>
                      </div>
                    )
                  }
                  if (roster.agents.length === 0) {
                    return <p className="text-muted-foreground">This project has no agents yet.</p>
                  }
                  return (
                    <>
                      {!hasVersionToAssign ? (
                        <p className="mb-2 text-xs text-muted-foreground">
                          Publish a version before assigning this skill.
                        </p>
                      ) : null}
                      <ItemGroup className="gap-1.5">
                      {roster.agents.map((agent) => {
                        const assigned = assignedByAgent.get(agent.publicId)
                        const pending = pendingAgent === agent.publicId
                        return (
                          <Item key={agent.publicId} variant="outline" size="xs">
                            <ItemMedia>
                              <Avatar className="size-6">
                                <AvatarFallback className="text-[10px]">
                                  {(agent.label || agent.name).slice(0, 2).toUpperCase()}
                                </AvatarFallback>
                              </Avatar>
                            </ItemMedia>
                            <ItemContent>
                              <ItemTitle className="truncate">
                                {agent.label || agent.name}
                                <span className="ml-2 text-xs font-normal text-muted-foreground">
                                  {agent.runtime}
                                </span>
                              </ItemTitle>
                            </ItemContent>
                            <ItemActions>
                              {!assignmentKnown ? (
                                detail.isPending ? (
                                  <Skeleton className="h-5 w-16" />
                                ) : null
                              ) : assigned ? (
                                <>
                                  <Badge variant="secondary">
                                    <Check aria-hidden />
                                    {assignedVersionLabel(assigned, versionNumberById)}
                                  </Badge>
                                  {roster.canManage ? (
                                    <Button
                                      size="xs"
                                      variant="destructive"
                                      disabled={pending}
                                      onClick={() => runUnassign(agent.publicId)}
                                    >
                                      Remove
                                    </Button>
                                  ) : null}
                                </>
                              ) : roster.canManage ? (
                                <Button
                                  size="xs"
                                  disabled={pending || !hasVersionToAssign}
                                  onClick={() => runAssign(agent.publicId)}
                                >
                                  Add
                                </Button>
                              ) : null}
                            </ItemActions>
                          </Item>
                        )
                      })}
                      </ItemGroup>
                    </>
                  )
                }}
              </RosterProvider>
            )}
          </CardContent>
        </Card>

        {/* 2 — Details, one labelled list with row dividers. */}
        <Card>
          <CardContent>
            <dl className="flex flex-col divide-y">
              {facts.map((row) => (
                <div
                  key={row.label}
                  className="flex items-start justify-between gap-6 py-2.5 first:pt-0 last:pb-0"
                >
                  <dt className="shrink-0 text-muted-foreground">{row.label}</dt>
                  <dd className="min-w-0 text-right">{row.value}</dd>
                </div>
              ))}
            </dl>
          </CardContent>
        </Card>

        {/* 3 — Version history. */}
        <Card>
          <CardHeader>
            <CardTitle>Version history</CardTitle>
          </CardHeader>
          <CardContent>
            {versions.isPending ? (
              <Skeleton className="h-16 w-full" />
            ) : versions.isError ? (
              <Alert variant="destructive">
                <AlertTitle>Could not load versions</AlertTitle>
                <AlertDescription>{errorMessage(versions.error)}</AlertDescription>
              </Alert>
            ) : (versions.data?.items ?? []).length === 0 ? (
              <p className="text-muted-foreground">No versions recorded.</p>
            ) : (
              <ol className="flex flex-col divide-y">
                {(versions.data?.items ?? []).map((version) => (
                  <li key={version.id} className="flex items-start gap-3 py-2.5 first:pt-0 last:pb-0">
                    <FileText aria-hidden className="mt-0.5 size-4 text-muted-foreground" />
                    <div className="min-w-0 flex-1">
                      <p className="flex items-center gap-2 text-sm font-medium">
                        v{version.version}
                        {latest && version.id === latest.id ? (
                          <Badge variant="secondary">latest</Badge>
                        ) : null}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {version.changelog || 'No changelog.'}
                      </p>
                    </div>
                    <span className="shrink-0 text-xs text-muted-foreground">
                      {version.created_at.slice(0, 10)}
                    </span>
                  </li>
                ))}
              </ol>
            )}
          </CardContent>
        </Card>
      </div>

      <DialogFooter>
        <Button variant="outline" onClick={onClose}>
          Close
        </Button>
      </DialogFooter>
    </>
  )
}
