/**
 * One issue, open beside the list.
 *
 * Port of OpenAgents `workspace/frontend/components/issues/issue-discussion.tsx`
 * and `issue-properties.tsx` (Apache-2.0, commit
 * 4d8890c382ae0951ee29090ace8d292232099a3c): header with the number, title and
 * status control, a properties list, the description, then the comment thread
 * and composer.
 *
 * Omitted: the assignee picker and participant list (PDO has no project-member
 * roster endpoint in this surface), attachments, mentions and agent progress.
 */
import { useState } from 'react'
import { ArrowLeft, Send } from 'lucide-react'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { Textarea } from '@/components/ui/textarea'
import {
  useCreateIssueComment,
  useProjectIssueDetail,
  useUpdateProjectIssue,
} from '@/hooks/use-project-issues'
import { errorMessage } from '@/lib/pdo-api'
import type { IssueStatus, ProjectIssue } from '@/lib/project-issues-api'

import { IssueAvatar, relativeTime, STATUS_LABELS, STATUS_ORDER, StatusIcon } from './IssueUi'

export function IssueDetail({
  organizationPublicId,
  projectPublicId,
  issueId,
  embedded = false,
  onBack,
  onEdit,
}: {
  organizationPublicId: string
  projectPublicId: string
  issueId: string
  embedded?: boolean
  onBack: () => void
  onEdit: (issue: ProjectIssue) => void
}) {
  const detail = useProjectIssueDetail(organizationPublicId, projectPublicId, issueId)
  const update = useUpdateProjectIssue(organizationPublicId, projectPublicId, issueId)
  const comment = useCreateIssueComment(organizationPublicId, projectPublicId, issueId)
  const [draft, setDraft] = useState('')

  if (detail.isPending) {
    return (
      <div className="flex flex-col gap-3 p-5 sm:p-8">
        <Skeleton className="h-6 w-2/3" />
        <Skeleton className="h-24 w-full" />
      </div>
    )
  }

  if (detail.isError || !detail.data) {
    return (
      <div className="p-5 sm:p-8">
        <Alert variant="destructive">
          <AlertTitle>Could not load the issue</AlertTitle>
          <AlertDescription>{errorMessage(detail.error)}</AlertDescription>
        </Alert>
      </div>
    )
  }

  const { issue, comments } = detail.data
  const status = update.isPending ? issue.status : issue.status

  const setStatus = (next: IssueStatus) => {
    if (next === issue.status) return
    update.mutate({ status: next })
  }

  const submitComment = () => {
    const content = draft.trim()
    if (!content || comment.isPending) return
    comment.mutate(content, { onSuccess: () => setDraft('') })
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex shrink-0 items-start gap-3 border-b px-5 py-4 sm:px-8">
        {!embedded && (
          <Button variant="ghost" size="icon-sm" aria-label="Back to issues" onClick={onBack}>
            <ArrowLeft />
          </Button>
        )}
        <StatusIcon status={status} className="mt-1" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-muted-foreground tabular-nums">#{issue.number}</span>
            <h2 className="min-w-0 text-base font-semibold break-words">{issue.title}</h2>
          </div>
          <p className="mt-1 text-xs text-muted-foreground">
            Opened {relativeTime(issue.created_at)} · updated {relativeTime(issue.updated_at)}
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => onEdit(issue)}>
          Edit
        </Button>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="flex flex-col gap-3 p-5 sm:p-8">
          <Card>
            <CardContent>
              <dl className="flex flex-col divide-y">
                <div className="flex items-start justify-between gap-6 py-2.5 first:pt-0">
                  <dt className="shrink-0 text-muted-foreground">Status</dt>
                  <dd className="min-w-0">
                    <select
                      aria-label="Issue status"
                      value={status}
                      onChange={(event) => setStatus(event.target.value as IssueStatus)}
                      className="h-8 rounded-lg border border-input bg-background px-2 text-sm"
                    >
                      {STATUS_ORDER.map((value) => (
                        <option key={value} value={value}>
                          {STATUS_LABELS[value]}
                        </option>
                      ))}
                    </select>
                  </dd>
                </div>
                <div className="flex items-start justify-between gap-6 py-2.5">
                  <dt className="shrink-0 text-muted-foreground">Assignee</dt>
                  <dd className="min-w-0 text-right">
                    {issue.assignee_user_id ? issue.assignee_user_id.slice(0, 8) : 'Unassigned'}
                  </dd>
                </div>
                <div className="flex items-start justify-between gap-6 py-2.5">
                  <dt className="shrink-0 text-muted-foreground">Due date</dt>
                  <dd className="min-w-0 text-right">{issue.due_date ?? '—'}</dd>
                </div>
                <div className="flex items-start justify-between gap-6 py-2.5 last:pb-0">
                  <dt className="shrink-0 text-muted-foreground">Labels</dt>
                  <dd className="flex min-w-0 flex-wrap justify-end gap-1.5">
                    {issue.labels.length > 0 ? (
                      issue.labels.map((label) => (
                        <Badge key={label} variant="secondary">
                          {label}
                        </Badge>
                      ))
                    ) : (
                      <span className="text-muted-foreground">—</span>
                    )}
                  </dd>
                </div>
              </dl>
            </CardContent>
          </Card>

          {update.isError || comment.isError ? (
            <Alert variant="destructive">
              <AlertTitle>Could not save the change</AlertTitle>
              <AlertDescription>{errorMessage(update.error ?? comment.error)}</AlertDescription>
            </Alert>
          ) : null}

          <section className="rounded-xl border p-4">
            <h2 className="mb-2 text-sm font-medium">Description</h2>
            {issue.description ? (
              <p className="text-sm leading-relaxed whitespace-pre-wrap">{issue.description}</p>
            ) : (
              <p className="text-sm text-muted-foreground">No description yet.</p>
            )}
          </section>

          <section className="rounded-xl border p-4">
            <h2 className="mb-3 text-sm font-medium">
              Comments{comments.length > 0 ? ` (${comments.length})` : ''}
            </h2>
            {comments.length === 0 ? (
              <p className="text-sm text-muted-foreground">No comments yet.</p>
            ) : (
              <ul className="flex flex-col divide-y">
                {comments.map((entry) => (
                  <li key={entry.id} className="flex items-start gap-3 py-3 first:pt-0">
                    <IssueAvatar name={entry.author_user_id} size={24} />
                    <div className="min-w-0 flex-1">
                      <p className="text-xs text-muted-foreground">
                        {entry.author_user_id.slice(0, 8)} · {relativeTime(entry.created_at)}
                      </p>
                      <p className="mt-0.5 text-sm whitespace-pre-wrap">{entry.content}</p>
                    </div>
                  </li>
                ))}
              </ul>
            )}

            <div className="mt-3 flex flex-col gap-2">
              <Textarea
                aria-label="New comment"
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                rows={3}
                placeholder="Add a comment…"
              />
              <div className="flex justify-end">
                <Button
                  size="sm"
                  onClick={submitComment}
                  disabled={!draft.trim() || comment.isPending}
                >
                  <Send aria-hidden />
                  {comment.isPending ? 'Sending…' : 'Comment'}
                </Button>
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>
  )
}
