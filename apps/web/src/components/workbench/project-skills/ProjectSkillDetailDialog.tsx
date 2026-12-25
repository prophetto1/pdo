/**
 * Skill detail view.
 *
 * Behaviour adapted from OpenAgents `workspace/frontend/components/skills/`
 * (Apache-2.0, commit 4d8890c382ae0951ee29090ace8d292232099a3c): per-agent
 * assignment pinned to a version, assignment retry states, version history
 * and the "Assigned" wording PDO uses while assignments are records.
 *
 * Presentation follows Lia's project Skills detail view (its rendition of the
 * JWC Library skill page): a quiet document layout with a mono identity line,
 * title, summary, category + tag pills, a meta line with a raw toggle, and
 * the rendered SKILL.md on a bordered reading card. The agent assignment list
 * and version history sit as clean divided sections using PDO's shared
 * shadcn primitives and MarkdownContent.
 *
 * Absent by design, because PDO has no public registry and no upstream
 * packages: author, namespace, license, source repo, CLI install, publish,
 * fork and unlist.
 */
import { Check, FileText } from 'lucide-react'
import { useEffect, useState } from 'react'

import { MarkdownContent } from '@/components/library/project-files/markdown-content'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Avatar, AvatarFallback } from '@/components/ui/avatar'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  Item,
  ItemActions,
  ItemContent,
  ItemGroup,
  ItemMedia,
  ItemTitle,
} from '@/components/ui/item'
import { Skeleton } from '@/components/ui/skeleton'
import {
  useAssignProjectSkill,
  useProjectSkillDetail,
  useProjectSkillVersions,
  useUnassignProjectSkill,
} from '@/hooks/use-project-skills'
import { useAgentRoster } from '@/lib/agent-builds-api'
import { errorMessage } from '@/lib/pdo-api'
import type { ProjectSkill, ProjectSkillInstallation } from '@/lib/project-skills-api'

import {
  formatSkillDate,
  formatSkillSize,
  skillCategoryLabel,
} from './SkillFilters'
import { SkillCategoryPill, SkillTagPill } from './skill-pills'

/** JWC Library-style prose rules for the rendered SKILL.md reading card. */
const DOC_PROSE_CLASS = [
  '[&>*:first-child]:mt-0 [&>*:last-child]:mb-0',
  '[&_h1]:mt-5 [&_h1]:mb-2 [&_h1]:text-[20px] [&_h1]:leading-tight [&_h1]:font-bold [&_h1]:tracking-[-0.015em]',
  '[&_h2]:mt-5 [&_h2]:mb-2 [&_h2]:border-t [&_h2]:pt-3.5 [&_h2]:text-[17px] [&_h2]:leading-tight [&_h2]:font-semibold [&_h2]:tracking-[-0.015em]',
  '[&_h3]:mt-4 [&_h3]:mb-1.5 [&_h3]:text-[15px] [&_h3]:font-semibold',
  '[&_p]:m-0 [&_p]:mb-3 [&_p]:text-sm [&_p]:leading-6 [&_p]:text-foreground',
  '[&_ul]:m-0 [&_ul]:mb-3 [&_ul]:list-disc [&_ul]:pl-5',
  '[&_ol]:m-0 [&_ol]:mb-3 [&_ol]:list-decimal [&_ol]:pl-5',
  '[&_li]:mb-1.5 [&_li]:text-sm [&_li]:leading-6 [&_li]:text-foreground',
  '[&_code]:rounded [&_code]:border [&_code]:bg-muted [&_code]:px-1 [&_code]:py-px [&_code]:font-mono [&_code]:text-xs',
  '[&_pre]:m-0 [&_pre]:mb-3 [&_pre]:overflow-auto [&_pre]:rounded-lg [&_pre]:bg-muted [&_pre]:p-3 [&_pre]:font-mono [&_pre]:text-xs',
  '[&_pre_code]:border-0 [&_pre_code]:bg-transparent [&_pre_code]:p-0',
  '[&_hr]:my-5 [&_hr]:border-border',
  '[&_a]:text-primary [&_a]:underline [&_a]:underline-offset-2',
  '[&_strong]:font-semibold [&_strong]:text-foreground',
  '[&_blockquote]:m-0 [&_blockquote]:mb-3 [&_blockquote]:border-l-2 [&_blockquote]:border-border [&_blockquote]:pl-3 [&_blockquote]:text-muted-foreground',
  '[&_table]:mb-3 [&_table]:w-full [&_table]:border-collapse [&_table]:text-[12.5px]',
  '[&_th]:border-b [&_th]:bg-muted [&_th]:px-2.5 [&_th]:py-2 [&_th]:text-left [&_th]:font-mono [&_th]:text-[10px] [&_th]:uppercase',
  '[&_td]:border-b [&_td]:px-2.5 [&_td]:py-2 [&_td]:align-top',
].join(' ')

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

function assignedVersionLabel(
  installation: ProjectSkillInstallation,
  versionNumberById: Map<string, string>,
): string {
  const version = installation.skill_version_id
    ? versionNumberById.get(installation.skill_version_id)
    : undefined
  return version ? `Assigned v${version}` : 'Assigned'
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
      <DialogContent
        className="flex max-h-[88dvh] flex-col gap-0 overflow-hidden p-0 sm:max-w-3xl"
        data-project-skill-detail=""
      >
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
  const [showRaw, setShowRaw] = useState(false)
  const detail = useProjectSkillDetail(organizationPublicId, projectPublicId, skill.id)
  const versions = useProjectSkillVersions(organizationPublicId, projectPublicId, skill.id)
  const roster = useHostedRoster({ organizationPublicId, projectPublicId })
  const assign = useAssignProjectSkill(organizationPublicId, projectPublicId, skill.id)
  const unassign = useUnassignProjectSkill(organizationPublicId, projectPublicId, skill.id)
  const [pendingAgent, setPendingAgent] = useState<string | null>(null)

  useEffect(() => {
    setShowRaw(false)
  }, [skill.id])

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

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5 sm:px-6">
        <DialogHeader className="m-0 gap-0 text-left">
          <div className="mb-1.5 flex flex-wrap items-center gap-2 font-mono text-[11px] tracking-[0.08em] text-muted-foreground uppercase">
            <span className="font-semibold text-foreground">Skill</span>
            <span className="break-all">{skill.slug}</span>
          </div>
          <DialogTitle className="m-0 text-[24px] leading-tight font-bold tracking-[-0.025em] break-words text-foreground">
            {skill.name}
          </DialogTitle>
          <DialogDescription className="m-0 mt-2 max-w-[760px] text-sm leading-6">
            {skill.summary || 'No summary yet.'}
          </DialogDescription>
        </DialogHeader>

        <div className="mt-2.5 flex flex-wrap gap-1.5">
          <SkillCategoryPill>{skillCategoryLabel(skill.category)}</SkillCategoryPill>
          {skill.tags.map((tag) => (
            <SkillTagPill key={tag}>{tag}</SkillTagPill>
          ))}
        </div>

        <div className="mt-2.5 flex flex-wrap items-center gap-x-3.5 gap-y-1.5 font-mono text-[11px] text-muted-foreground">
          <span>skills/{skill.slug}/SKILL.md</span>
          <span>Updated {formatSkillDate(skill.updated_at)}</span>
          <span>{latest ? formatSkillSize(latest.content) : '—'}</span>
          {latest?.content ? (
            <Button
              variant="link"
              size="sm"
              type="button"
              className="h-auto p-0 font-mono text-[11px] font-semibold"
              onClick={() => setShowRaw((current) => !current)}
            >
              {showRaw ? 'View rendered SKILL.md' : 'View raw SKILL.md'}
            </Button>
          ) : null}
        </div>

        {mutationError ? (
          <Alert variant="destructive" className="mt-4">
            <AlertTitle>Could not change the assignment</AlertTitle>
            <AlertDescription>{errorMessage(mutationError)}</AlertDescription>
          </Alert>
        ) : null}

        <section className="mt-5 border-t pt-4">
          <h3 className="text-sm font-medium">Add to agent</h3>
          <div className="mt-2">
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
            {(() => {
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
                return (
                  <p className="text-sm text-muted-foreground">This project has no agents yet.</p>
                )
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
            })()}
          </div>
        </section>

        <section className="mt-4">
          {latest?.content ? (
            <div
              className="rounded-[14px] border bg-card px-4 py-4 sm:px-6 sm:py-5"
              data-project-skill-doc=""
            >
              {showRaw ? (
                <pre className="m-0 overflow-auto font-mono text-xs leading-5 break-words whitespace-pre-wrap text-foreground">
                  {latest.content}
                </pre>
              ) : (
                <div className={DOC_PROSE_CLASS}>
                  <MarkdownContent content={latest.content} />
                </div>
              )}
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">This skill has no content yet.</p>
          )}
        </section>

        <section className="mt-5 border-t pt-4">
          <h3 className="text-sm font-medium">Version history</h3>
          <div className="mt-2">
            {versions.isPending ? (
              <Skeleton className="h-16 w-full" />
            ) : versions.isError ? (
              <Alert variant="destructive">
                <AlertTitle>Could not load versions</AlertTitle>
                <AlertDescription>{errorMessage(versions.error)}</AlertDescription>
              </Alert>
            ) : (versions.data?.items ?? []).length === 0 ? (
              <p className="text-sm text-muted-foreground">No versions recorded.</p>
            ) : (
              <ol className="flex flex-col divide-y">
                {(versions.data?.items ?? []).map((version) => (
                  <li
                    key={version.id}
                    className="flex items-start gap-3 py-2.5 first:pt-0 last:pb-0"
                  >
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
          </div>
        </section>
      </div>

      <DialogFooter className="shrink-0 border-t px-5 py-3 sm:px-6">
        <Button variant="outline" size="sm" onClick={onClose}>
          Close
        </Button>
      </DialogFooter>
    </div>
  )
}
