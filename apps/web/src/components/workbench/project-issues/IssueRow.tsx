/**
 * One issue, as a list row or a board card.
 *
 * Port of OpenAgents `workspace/frontend/components/issues/issue-row.tsx`
 * (Apache-2.0, commit 4d8890c382ae0951ee29090ace8d292232099a3c): status icon,
 * number, title, labels, relative time, a one-paragraph preview, then the author
 * and assignee footer with the comment count.
 *
 * Omitted with their data sources: unread counts and signals, working/agent
 * progress, the copy-link button, and delete — PDO's issue API has no delete.
 */
import { MessageSquare } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/cn'
import type { ProjectIssue } from '@/lib/project-issues-api'

import { IssueAvatar, relativeTime, StatusIcon } from './IssueUi'

const preview = (description: string) =>
  description
    .split(/\n\s*\n/)[0]
    .replace(/[#*_`>]/g, '')
    .trim()

export function IssueRow({
  issue,
  asCard = false,
  isSelected,
  onSelect,
}: {
  issue: ProjectIssue
  asCard?: boolean
  isSelected: boolean
  onSelect: () => void
}) {
  const time = (
    <time dateTime={issue.updated_at} title={issue.updated_at}>
      {relativeTime(issue.updated_at)}
    </time>
  )

  return (
    <button
      type="button"
      aria-current={isSelected ? true : undefined}
      onClick={onSelect}
      className={cn(
        'group w-full text-left transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none focus-visible:ring-inset',
        asCard
          ? 'rounded-lg border border-border/70 bg-background p-4 shadow-xs hover:border-foreground/20'
          : 'flex items-start gap-3 px-5 py-4 hover:bg-muted/40 sm:px-8',
        isSelected && 'bg-accent ring-1 ring-foreground/20 ring-inset hover:bg-accent',
      )}
    >
      <StatusIcon status={issue.status} className={cn('mt-0.5', asCard && 'hidden')} />
      <div className="min-w-0 flex-1">
        <div className={cn('flex gap-4', asCard ? 'items-start' : 'items-center')}>
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-1.5">
            {issue.number != null && (
              <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
                #{issue.number}
              </span>
            )}
            <span
              className={cn(
                'min-w-0 text-sm leading-5 font-medium text-foreground',
                asCard ? 'line-clamp-3' : 'truncate',
              )}
            >
              {issue.title}
            </span>
            {issue.labels.length > 0 && (
              <span className="flex max-w-full flex-wrap gap-1.5">
                {issue.labels.map((label) => (
                  <Badge key={label} variant="secondary">
                    {label}
                  </Badge>
                ))}
              </span>
            )}
          </div>
          {!asCard && (
            <span className="hidden shrink-0 text-xs text-muted-foreground sm:block">{time}</span>
          )}
        </div>
        {issue.description && (
          <p
            className={cn(
              'mt-1 text-xs leading-5 text-muted-foreground',
              asCard ? 'line-clamp-2' : 'truncate',
            )}
          >
            {preview(issue.description)}
          </p>
        )}
        <div
          className={cn(
            'flex flex-wrap items-center gap-x-2 gap-y-1.5 text-xs text-muted-foreground',
            asCard ? 'mt-4' : 'mt-2',
          )}
        >
          <IssueAvatar name={issue.created_by_user_id} size={18} />
          <span className="truncate">{issue.created_by_user_id.slice(0, 8)}</span>
          {issue.assignee_user_id && (
            <span className="ml-2 inline-flex min-w-0 items-center gap-1.5">
              <IssueAvatar name={issue.assignee_user_id} size={18} />
              <span className="truncate">
                Assignee: {issue.assignee_user_id.slice(0, 8)}
              </span>
            </span>
          )}
          {asCard && <span className="ml-auto shrink-0">{time}</span>}
        </div>
      </div>
    </button>
  )
}
