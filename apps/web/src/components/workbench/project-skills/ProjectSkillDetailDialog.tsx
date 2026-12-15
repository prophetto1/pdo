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
 */
import { useQuery } from '@tanstack/react-query'
import { Check, FileText } from 'lucide-react'
import { useState } from 'react'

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
import { listAgentDefinitions } from '@/lib/agent-definitions-api'
import { errorMessage } from '@/lib/pdo-api'
import type { ProjectSkill } from '@/lib/project-skills-api'

import { ProjectSkillLogo } from './ProjectSkillCard'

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
  const agents = useQuery({
    queryKey: ['agent-definitions', organizationPublicId, projectPublicId],
    queryFn: () => listAgentDefinitions(organizationPublicId, projectPublicId),
    staleTime: 30_000,
  })
  const assign = useAssignProjectSkill(organizationPublicId, projectPublicId, skill.id)
  const unassign = useUnassignProjectSkill(organizationPublicId, projectPublicId, skill.id)
  const [pendingAgent, setPendingAgent] = useState<string | null>(null)

  const installations = detail.data?.installations ?? []
  const assignedByAgent = new Map(
    installations.map((installation) => [installation.agent_public_id, installation]),
  )
  const projectAgents = agents.data?.items ?? []
  const latest = detail.data?.latest_version ?? skill.latest_version
  const mutationError = assign.error ?? unassign.error

  const runAssign = (agentPublicId: string) => {
    setPendingAgent(agentPublicId)
    assign.mutate(
      { agent_public_id: agentPublicId, version_id: skill.latest_version_id },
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
            {agents.isPending ? (
              <Skeleton className="h-16 w-full" />
            ) : agents.isError ? (
              <Alert variant="destructive">
                <AlertTitle>Could not load project agents</AlertTitle>
                <AlertDescription>{errorMessage(agents.error)}</AlertDescription>
              </Alert>
            ) : projectAgents.length === 0 ? (
              <p className="text-muted-foreground">This project has no agents yet.</p>
            ) : (
              <ItemGroup className="gap-1.5">
                {projectAgents.map((agent) => {
                  const assigned = assignedByAgent.get(agent.public_id)
                  const pending = pendingAgent === agent.public_id
                  return (
                    <Item key={agent.public_id} variant="outline" size="xs">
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
                            {agent.agent_type}
                          </span>
                        </ItemTitle>
                      </ItemContent>
                      <ItemActions>
                        {assigned ? (
                          <>
                            <Badge variant="secondary">
                              <Check aria-hidden />
                              Assigned
                            </Badge>
                            <Button
                              size="xs"
                              variant="destructive"
                              disabled={pending}
                              onClick={() => runUnassign(agent.public_id)}
                            >
                              Remove
                            </Button>
                          </>
                        ) : (
                          <Button size="xs" disabled={pending} onClick={() => runAssign(agent.public_id)}>
                            Add
                          </Button>
                        )}
                      </ItemActions>
                    </Item>
                  )
                })}
              </ItemGroup>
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
