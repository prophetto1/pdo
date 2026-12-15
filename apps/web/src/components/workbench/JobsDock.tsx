'use client'

import {
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import {
  IconArrowUp,
  IconCheck,
  IconPlus,
  IconRefresh,
  IconSend,
  IconTargetArrow,
  IconTrash,
  IconX,
} from '@tabler/icons-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Textarea } from '@/components/ui/textarea'
import { useSessionScope } from '@/contexts/session-scope'
import { useJobs } from '@/hooks/use-jobs'
import { cn } from '@/lib/cn'
import { typographyStyle } from '@/lib/design-system'
import type { JobMessage, JobRecord, JobStatus } from '@/types/jobs'

const senderPalette = [
  '#da7756',
  '#10a37f',
  '#4285f4',
  '#8b5cf6',
  '#2fe898',
  '#f59e0b',
  '#ec4899',
  '#14b8a6',
]

const systemSenders = new Set(['system', 'user', 'jon'])

function hashSender(value: string) {
  let hash = 0
  for (const char of value) hash = (hash * 31 + char.charCodeAt(0)) >>> 0
  return hash
}

function senderColor(sender = '') {
  const normalized = sender.trim().toLowerCase()
  if (!normalized || normalized === 'system') return 'hsl(var(--muted-foreground))'
  if (normalized === 'user' || normalized === 'jon') return 'hsl(var(--foreground))'
  return senderPalette[hashSender(normalized) % senderPalette.length]
}

function normalizeSender(sender = '') {
  return sender.trim() || 'system'
}

function isDeleted(message?: JobMessage) {
  return Boolean(message?.deleted)
}

function visibleMessages(messages: JobMessage[]) {
  return messages.filter((message) => !isDeleted(message))
}

function messageTime(message: JobMessage) {
  if (message.time) return message.time
  if (!message.timestamp) return ''
  return new Date(message.timestamp * 1000).toLocaleTimeString([], {
    hour: 'numeric',
    minute: '2-digit',
  })
}

function messageKind(message: JobMessage) {
  return message.type || message.msg_type || 'chat'
}

function isProposalMessage(message: JobMessage) {
  const kind = messageKind(message)
  return kind === 'suggestion' || kind === 'job_proposal' || message.text.trim().startsWith('[suggestion]')
}

function activeMessageCount(job: JobRecord) {
  return visibleMessages(job.messages ?? []).length
}

function statusDotClass(status: JobStatus, archived: boolean) {
  if (archived) return 'bg-rose-500/80 ring-1 ring-rose-500/25'
  if (status === 'active') return 'bg-emerald-500 ring-1 ring-emerald-500/30'
  if (status === 'closed') return 'bg-muted-foreground/45'
  return 'bg-amber-400/90 ring-1 ring-amber-400/25'
}

function statusAccentClass(status: JobStatus, archived: boolean) {
  if (archived) return 'shadow-[inset_3px_0_0_hsl(var(--destructive)/0.55)]'
  if (status === 'active') return 'shadow-[inset_3px_0_0_hsl(var(--primary)/0.85)]'
  if (status === 'closed') return 'shadow-[inset_3px_0_0_hsl(var(--muted-foreground)/0.35)]'
  return 'shadow-[inset_3px_0_0_rgb(251_191_36/0.85)]'
}

type JobsHeaderTab = 'all' | JobStatus | 'archive'

const headerTabs: Array<{ id: JobsHeaderTab; label: string }> = [
  { id: 'all', label: 'All' },
  { id: 'todo', label: 'To do' },
  { id: 'active', label: 'Active' },
  { id: 'closed', label: 'Closed' },
  { id: 'archive', label: 'Archive' },
]

const statusToggleTabs: Array<{ id: JobStatus; label: string }> = [
  { id: 'todo', label: 'To do' },
  { id: 'active', label: 'Active' },
  { id: 'closed', label: 'Closed' },
]

const jobsTabTriggerClassName =
  'flex h-full shrink-0 items-center gap-1.5 border-b-2 border-transparent bg-transparent px-0 text-muted-foreground shadow-none transition-[border-color,color,transform] duration-150 active:scale-[0.98] hover:text-foreground disabled:opacity-50'

function JobsDockHeader({
  activeTab,
  counts,
  disabled,
  headerNavigation,
  inThread,
  onBack,
  onClose,
  onCreate,
  onRefresh,
  onTabChange,
}: {
  activeTab: JobsHeaderTab
  counts: Record<JobsHeaderTab, number>
  disabled: boolean
  headerNavigation?: ReactNode
  inThread: boolean
  onBack: () => void
  onClose?: () => void
  onCreate: () => void
  onRefresh: () => void
  onTabChange?: (tab: JobsHeaderTab) => void
}) {
  return (
    <>
      {headerNavigation ? (
        <div
          className="flex w-full min-w-0 shrink-0 items-stretch overflow-hidden border-b border-border bg-background px-2"
          style={{ height: 'var(--shell-chrome-header, 36px)' }}
        >
          <div className="flex min-w-0 flex-1">{headerNavigation}</div>
        </div>
      ) : null}
      {/* Single dock header: jobs sections — height matches agents/chat chrome. */}
      <div
        className="flex w-full min-w-0 shrink-0 items-stretch gap-2 overflow-hidden border-b border-border bg-background px-2"
        style={{ height: 'var(--shell-chrome-header, 36px)' }}
      >
        {inThread ? (
          <Button
            aria-label="Back to jobs"
            className="size-7 shrink-0 self-center rounded-[4px] border border-border/70 active:scale-95"
            onClick={onBack}
            size="icon-xs"
            type="button"
            variant="ghost"
          >
            <IconArrowUp className="size-3.5 -rotate-90" />
          </Button>
        ) : null}

        {!inThread ? (
          <div className="flex h-full min-w-0 flex-1 flex-wrap items-stretch gap-x-4 gap-y-0 overflow-x-hidden overflow-y-hidden">
            {headerTabs.map((tab) => {
              const selected = activeTab === tab.id
              return (
                <button
                  aria-pressed={selected}
                  className={cn(
                    jobsTabTriggerClassName,
                    selected && 'border-b-foreground text-foreground',
                    tab.id === 'active' && selected && 'text-emerald-600 dark:text-emerald-400',
                    tab.id === 'todo' && selected && 'text-amber-600 dark:text-amber-400',
                    tab.id === 'archive' && selected && 'text-rose-500'
                  )}
                  disabled={disabled}
                  key={tab.id}
                  onClick={() => onTabChange?.(tab.id)}
                  style={typographyStyle('ui.body-strong')}
                  type="button"
                >
                  <span>{tab.label}</span>
                  {counts[tab.id] > 0 ? (
                    <Badge
                      className="h-4 min-w-4 shrink-0 rounded-[4px] border-border/50 bg-muted/70 px-1 text-muted-foreground"
                      style={typographyStyle('code.stat')}
                      variant="secondary"
                    >
                      {counts[tab.id]}
                    </Badge>
                  ) : null}
                </button>
              )
            })}
          </div>
        ) : (
          <div className="flex min-w-0 flex-1 items-center self-center text-[13px] font-semibold text-foreground">
            Job thread
          </div>
        )}

        <div className="flex shrink-0 items-center gap-1 self-center">
          {!inThread ? (
            <Button
              aria-label="Refresh jobs"
              className="h-7 px-2 text-xs active:scale-95"
              disabled={disabled}
              onClick={onRefresh}
              size="sm"
              type="button"
              variant="ghost"
            >
              <IconRefresh className="size-3.5" />
            </Button>
          ) : null}
          {!inThread ? (
            <Button
              aria-label="Create job"
              className="h-7 shrink-0 self-center px-2 text-xs active:scale-95"
              disabled={disabled}
              onClick={onCreate}
              size="sm"
              type="button"
            >
              <IconPlus className="size-3.5" />
              New
            </Button>
          ) : null}
          {onClose ? (
            <Button
              aria-label="Close dock"
              className="h-7 w-7 active:scale-95"
              onClick={onClose}
              size="icon-xs"
              type="button"
              variant="ghost"
            >
              <IconX className="size-3.5" />
            </Button>
          ) : null}
        </div>
      </div>
    </>
  )
}

function participantNames(job: JobRecord, messages: JobMessage[]) {
  const names = new Set<string>()
  if (job.assignee?.trim()) names.add(job.assignee.trim())
  for (const message of messages) {
    const sender = normalizeSender(message.sender)
    if (!systemSenders.has(sender.toLowerCase())) names.add(sender)
  }
  return [...names]
}

function inferReplyTarget(job: JobRecord, messages: JobMessage[]) {
  if (job.assignee?.trim()) return job.assignee.trim()
  for (const message of [...messages].reverse()) {
    const sender = normalizeSender(message.sender)
    if (!systemSenders.has(sender.toLowerCase())) return sender
  }
  return ''
}

function hasExplicitMention(text: string) {
  return /(^|\s)@[a-z][\w-]*/i.test(text) || /(^|\s)@(all|both)\b/i.test(text)
}

function attachmentName(attachment: unknown, index: number) {
  if (typeof attachment === 'object' && attachment !== null && 'name' in attachment) {
    const name = String((attachment as { name?: unknown }).name ?? '').trim()
    if (name) return name
  }
  return `Attachment ${index + 1}`
}

function attachmentUrl(attachment: unknown) {
  if (typeof attachment === 'object' && attachment !== null && 'url' in attachment) {
    const url = String((attachment as { url?: unknown }).url ?? '').trim()
    return url || null
  }
  return null
}

function EmptyState({ children }: { children: string }) {
  return (
    <div className="rounded-md border border-dashed border-border/70 px-3 py-5 text-center text-muted-foreground" style={typographyStyle('ui.caption')}>
      {children}
    </div>
  )
}

function JobCreateForm({
  disabled,
  onCancel,
  onCreate,
}: {
  disabled: boolean
  onCancel: () => void
  onCreate: (input: { body?: string; title: string }) => Promise<unknown>
}) {
  const bodyRef = useRef<HTMLTextAreaElement | null>(null)
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')

  const canCreate = title.trim().length > 0 && !disabled

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!canCreate) return
    const created = await onCreate({
      body: body.trim(),
      title: title.trim(),
    })
    if (created) {
      setTitle('')
      setBody('')
      onCancel()
    }
  }

  const handleTitleKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter') {
      event.preventDefault()
      bodyRef.current?.focus()
    }
    if (event.key === 'Escape') onCancel()
  }

  return (
    <form
      className="border-b border-border/70 bg-muted/35 px-3 py-2"
      onSubmit={handleSubmit}
    >
      <Input
        autoFocus
        className="h-8 rounded-[5px] text-[13px]"
        maxLength={120}
        onChange={(event) => setTitle(event.target.value)}
        onKeyDown={handleTitleKeyDown}
        placeholder="Job title"
        value={title}
      />
      <Textarea
        className="mt-2 min-h-14 resize-none rounded-[5px] text-[13px]"
        maxLength={1000}
        onChange={(event) => setBody(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Escape') onCancel()
        }}
        placeholder="Description (optional)"
        ref={bodyRef}
        rows={2}
        value={body}
      />
      <div className="mt-2 flex items-center justify-end gap-2">
        <Button onClick={onCancel} size="xs" type="button" variant="ghost">
          Cancel
        </Button>
        <Button disabled={!canCreate} size="xs" type="submit">
          Create
        </Button>
      </div>
    </form>
  )
}

function JobRow({
  active,
  job,
  onSelect,
}: {
  active: boolean
  job: JobRecord
  onSelect: (id: number) => void
}) {
  const messageCount = activeMessageCount(job)

  return (
    <button
      className={cn(
        'flex w-full min-w-0 items-center gap-2.5 border-b border-border/35 px-3 py-2.5 text-left transition-colors hover:bg-muted/40',
        statusAccentClass(job.status, job.archived),
        active && 'bg-primary/8',
        job.archived && 'opacity-75'
      )}
      onClick={() => onSelect(job.id)}
      type="button"
    >
      <span
        aria-hidden
        className={cn('size-2 shrink-0 rounded-full', statusDotClass(job.status, job.archived))}
      />
      <span className="min-w-0 flex-1 text-[13px] font-medium leading-snug text-foreground">
        {job.title}
      </span>
      {messageCount > 0 ? (
        <span className="shrink-0 rounded-full bg-muted/60 px-1.5 py-0.5 text-[10px] tabular-nums text-muted-foreground">
          {messageCount}
        </span>
      ) : null}
    </button>
  )
}

function JobGroupHeader({
  collapsed,
  count,
  label,
  onToggle,
  status,
}: {
  collapsed?: boolean
  count: number
  label: string
  onToggle?: () => void
  status: JobStatus
}) {
  const content = (
    <>
      <span
        aria-hidden
        className={cn('size-1.5 shrink-0 rounded-full', statusDotClass(status, false))}
      />
      <span className="uppercase tracking-[0.06em]">{label}</span>
      {count > 0 ? (
        <span className="text-muted-foreground">({count})</span>
      ) : (
        <span className="text-muted-foreground/70">(empty)</span>
      )}
    </>
  )

  if (onToggle) {
    return (
      <button
        className={cn(
          'flex w-full items-center gap-2 border-b border-border/50 bg-muted/20 px-3 py-2 text-left text-[10px] font-semibold text-muted-foreground transition-colors hover:bg-muted/35 hover:text-foreground',
          collapsed && 'opacity-80'
        )}
        onClick={onToggle}
        type="button"
      >
        {content}
      </button>
    )
  }

  return (
    <div className="flex items-center gap-2 border-b border-border/50 bg-muted/20 px-3 py-2 text-[10px] font-semibold text-muted-foreground">
      {content}
    </div>
  )
}

function JobsGroupedList({
  activeJobId,
  lanes,
  onSelect,
}: {
  activeJobId: number | null
  lanes: Array<{ jobs: JobRecord[]; status: JobStatus }>
  onSelect: (id: number) => void
}) {
  const [closedExpanded, setClosedExpanded] = useState(false)
  const groupLabels: Record<JobStatus, string> = {
    active: 'Active',
    closed: 'Closed',
    todo: 'To do',
  }

  return (
    <div className="pb-2">
      {lanes.map((lane) => {
        const isClosed = lane.status === 'closed'
        const collapsed = isClosed && !closedExpanded && lane.jobs.length > 0
        const showHeader = lane.status !== 'todo' || lane.jobs.length > 0

        if (!showHeader && lane.jobs.length === 0) return null

        return (
          <section key={lane.status}>
            {showHeader ? (
              <JobGroupHeader
                collapsed={collapsed}
                count={lane.jobs.length}
                label={groupLabels[lane.status]}
                onToggle={isClosed ? () => setClosedExpanded((value) => !value) : undefined}
                status={lane.status}
              />
            ) : null}
            {!collapsed
              ? lane.jobs.map((job) => (
                  <JobRow
                    active={job.id === activeJobId}
                    job={job}
                    key={job.id}
                    onSelect={onSelect}
                  />
                ))
              : null}
          </section>
        )
      })}
    </div>
  )
}

function JobStatusToggles({
  archived,
  disabled,
  onArchive,
  onStatusChange,
  status,
}: {
  archived: boolean
  disabled: boolean
  onArchive: () => void
  onStatusChange: (status: JobStatus) => void
  status: JobStatus
}) {
  return (
    <div className="flex min-w-0 shrink items-center gap-0.5 rounded-[4px] border border-border/70 bg-muted/25 p-0.5">
      {statusToggleTabs.map((tab) => {
        const selected = !archived && status === tab.id
        return (
          <button
            aria-pressed={selected}
            className={cn(
              'rounded-[3px] px-2 py-1 text-[9px] font-semibold uppercase tracking-[0.05em] text-muted-foreground transition-colors hover:text-foreground disabled:opacity-50',
              selected && 'bg-background text-foreground shadow-sm',
              tab.id === 'todo' && selected && 'text-amber-600 dark:text-amber-400',
              tab.id === 'active' && selected && 'text-emerald-600 dark:text-emerald-400',
              tab.id === 'closed' && selected && 'text-muted-foreground'
            )}
            disabled={disabled}
            key={tab.id}
            onClick={() => onStatusChange(tab.id)}
            type="button"
          >
            {tab.label}
          </button>
        )
      })}
      <button
        aria-pressed={archived}
        className={cn(
          'rounded-[3px] px-2 py-1 text-[9px] font-semibold uppercase tracking-[0.05em] text-muted-foreground transition-colors hover:text-foreground disabled:opacity-50',
          archived && 'bg-background text-rose-500 shadow-sm'
        )}
        disabled={disabled || archived}
        onClick={onArchive}
        type="button"
      >
        Archive
      </button>
    </div>
  )
}

function ReplyTargetControl({
  disabled,
  onTargetChange,
  participants,
  target,
}: {
  disabled: boolean
  onTargetChange: (target: string) => void
  participants: string[]
  target: string
}) {
  const cycleTarget = () => {
    if (!participants.length) return
    const index = participants.findIndex((item) => item.toLowerCase() === target.toLowerCase())
    onTargetChange(participants[(index + 1 + participants.length) % participants.length])
  }

  return (
    <div className="flex min-w-0 items-center gap-1.5">
      <IconTooltip
        label={participants.length ? 'Cycle reply target' : 'No worker target found yet'}
      >
        <Button
          className={cn(
            'h-6 min-w-0 rounded-full border px-2 text-[11px] font-semibold',
            target
              ? 'border-primary/35 bg-primary/10 text-foreground'
              : 'border-border/70 bg-muted/30 text-muted-foreground'
          )}
          disabled={disabled || participants.length === 0}
          onClick={cycleTarget}
          size="xs"
          type="button"
          variant="ghost"
        >
          <IconTargetArrow className="size-3" />
          <span className="text-[9px] uppercase tracking-[0.05em] text-muted-foreground">To</span>
          {target ? (
            <span className="min-w-0 truncate" style={{ color: senderColor(target) }}>
              @{target}
            </span>
          ) : (
            <span>none</span>
          )}
        </Button>
      </IconTooltip>
      {target ? (
        <Button
          aria-label="Clear reply target"
          className="size-6 rounded-full"
          disabled={disabled}
          onClick={() => onTargetChange('')}
          size="icon-xs"
          type="button"
          variant="ghost"
        >
          <IconX className="size-3" />
        </Button>
      ) : null}
    </div>
  )
}

function JobMessageItem({
  disabled,
  index,
  message,
  onDelete,
  onResolve,
}: {
  disabled: boolean
  index: number
  message: JobMessage
  onDelete: (message: JobMessage) => void
  onResolve: (message: JobMessage, resolution: 'accepted' | 'dismissed' | 'resolved', index: number) => void
}) {
  const sender = normalizeSender(message.sender)
  const proposal = isProposalMessage(message)
  const color = senderColor(sender)
  const attachments = message.attachments ?? []

  return (
    <article
      className={cn(
        'rounded-[6px] border border-transparent px-3 py-2.5',
        proposal && 'border-primary/35 bg-primary/5',
        !proposal && 'border-border/20 hover:border-border/40 hover:bg-muted/20'
      )}
    >
      <div className="flex min-w-0 items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-1.5">
            {proposal ? <Badge variant="secondary">Suggestion</Badge> : null}
            <span className="text-xs font-bold" style={{ color }}>
              {sender}
            </span>
            {message.resolved ? <Badge variant="outline">{message.resolved}</Badge> : null}
            <span className="text-[11px] text-muted-foreground">{messageTime(message)}</span>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {proposal && !message.resolved ? (
            <>
              <Button
                className="h-6 rounded-[5px] px-2 text-[11px] text-emerald-500"
                disabled={disabled}
                onClick={() => onResolve(message, 'accepted', index)}
                size="xs"
                type="button"
                variant="outline"
              >
                Accept
              </Button>
              <Button
                className="h-6 rounded-[5px] px-2 text-[11px]"
                disabled={disabled}
                onClick={() => onResolve(message, 'dismissed', index)}
                size="xs"
                type="button"
                variant="ghost"
              >
                Dismiss
              </Button>
            </>
          ) : null}
          {message.id !== undefined && message.id !== null ? (
            <IconTooltip label="Delete message">
              <Button
                aria-label="Delete message"
                className="size-6 rounded-[5px] text-muted-foreground"
                disabled={disabled}
                onClick={() => onDelete(message)}
                size="icon-xs"
                type="button"
                variant="ghost"
              >
                <IconTrash className="size-3" />
              </Button>
            </IconTooltip>
          ) : null}
        </div>
      </div>

      {message.text ? (
        <div className="mt-1.5 whitespace-pre-wrap text-[13px] leading-[1.5] text-foreground">
          {message.text}
        </div>
      ) : null}

      {attachments.length ? (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {attachments.map((attachment, attachmentIndex) => {
            const url = attachmentUrl(attachment)
            const name = attachmentName(attachment, attachmentIndex)
            return url ? (
              <a
                className="rounded-[5px] border border-border/70 px-2 py-1 text-[11px] text-muted-foreground hover:text-foreground"
                href={url}
                key={`${name}-${attachmentIndex}`}
                rel="noreferrer"
                target="_blank"
              >
                {name}
              </a>
            ) : (
              <span
                className="rounded-[5px] border border-border/70 px-2 py-1 text-[11px] text-muted-foreground"
                key={`${name}-${attachmentIndex}`}
              >
                {name}
              </span>
            )
          })}
        </div>
      ) : null}
    </article>
  )
}

function JobThread({
  disabled,
  job,
  messages,
  messagesLoading,
  onArchive,
  onDeleteMessage,
  onResolveMessage,
  onSendMessage,
  onStatusChange,
  onUpdate,
}: {
  disabled: boolean
  job: JobRecord
  messages: JobMessage[]
  messagesLoading: boolean
  onArchive: () => void
  onDeleteMessage: (message: JobMessage) => void
  onResolveMessage: (message: JobMessage, resolution: 'accepted' | 'dismissed' | 'resolved', index: number) => void
  onSendMessage: (jobId: number, text: string) => Promise<unknown>
  onStatusChange: (status: JobStatus) => void
  onUpdate: (job: JobRecord, input: { title?: string }) => void
}) {
  const messageRef = useRef<HTMLTextAreaElement | null>(null)
  const lastJobId = useRef<number | null>(null)
  const [editing, setEditing] = useState(false)
  const [title, setTitle] = useState('')
  const [message, setMessage] = useState('')
  const [replyTarget, setReplyTarget] = useState('')
  const [starterPrefill, setStarterPrefill] = useState(false)

  const renderedMessages = useMemo(() => visibleMessages(messages), [messages])
  const participants = useMemo(
    () => (job ? participantNames(job, renderedMessages) : []),
    [job, renderedMessages]
  )

  useEffect(() => {
    if (!job || lastJobId.current === job.id) return
    lastJobId.current = job.id
    setEditing(false)
    setTitle(job.title)
    const target = inferReplyTarget(job, renderedMessages)
    setReplyTarget(target)
    if (target && renderedMessages.length === 0) {
      setMessage(`@${target} start this job`)
      setStarterPrefill(true)
    } else {
      setMessage('')
      setStarterPrefill(false)
    }
    if (messageRef.current) messageRef.current.style.height = 'auto'
  }, [job, renderedMessages])

  const saveTitle = () => {
    if (!title.trim() || title.trim() === job.title) {
      setEditing(false)
      return
    }
    onUpdate(job, { title: title.trim() })
    setEditing(false)
  }

  const sendCurrentMessage = async () => {
    const trimmed = message.trim()
    if (!trimmed) return
    const outbound = replyTarget && !hasExplicitMention(trimmed)
      ? `@${replyTarget} ${trimmed}`
      : trimmed
    const result = await onSendMessage(job.id, outbound)
    if (result) {
      setMessage('')
      setStarterPrefill(false)
      if (messageRef.current) messageRef.current.style.height = 'auto'
    }
  }

  const submitMessage = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    void sendCurrentMessage()
  }

  const handleMessageChange = (event: FormEvent<HTMLTextAreaElement>) => {
    const input = event.currentTarget
    setMessage(input.value)
    setStarterPrefill(false)
    input.style.height = 'auto'
    input.style.height = `${Math.min(input.scrollHeight, 128)}px`
  }

  const clearStarterPrefill = () => {
    if (!starterPrefill) return
    setMessage('')
    setStarterPrefill(false)
  }

  const handleMessageKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      void sendCurrentMessage()
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-background">
      <div className="flex min-h-11 shrink-0 flex-col gap-2 border-b border-border/70 bg-card px-3 py-2">
        <div className="flex min-w-0 items-center gap-2">
          {editing ? (
            <div className="flex min-w-0 flex-1 items-center gap-1">
              <Input
                autoFocus
                className="h-7 min-w-0 flex-1 rounded-[4px] px-2 text-[13px] font-semibold"
                maxLength={120}
                onChange={(event) => setTitle(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') saveTitle()
                  if (event.key === 'Escape') setEditing(false)
                }}
                value={title}
              />
              <Button aria-label="Cancel edit" onClick={() => setEditing(false)} size="icon-xs" type="button" variant="ghost">
                <IconX className="size-3" />
              </Button>
              <Button aria-label="Save job" disabled={disabled || !title.trim()} onClick={saveTitle} size="icon-xs" type="button">
                <IconCheck className="size-3" />
              </Button>
            </div>
          ) : (
            <IconTooltip label="Edit job title">
              <button
                className="min-w-0 flex-1 truncate text-left text-[13px] font-semibold text-foreground hover:text-foreground/90"
                disabled={disabled}
                onClick={() => {
                  setTitle(job.title)
                  setEditing(true)
                }}
                type="button"
              >
                {job.title}
              </button>
            </IconTooltip>
          )}
        </div>
        <JobStatusToggles
          archived={job.archived}
          disabled={disabled}
          onArchive={onArchive}
          onStatusChange={onStatusChange}
          status={job.status}
        />
      </div>

      {job.body ? (
        <div
          className={cn(
            'mx-3 mt-3 shrink-0 rounded-[4px] border px-3 py-2.5 text-[12px] leading-relaxed text-muted-foreground',
            statusAccentClass(job.status, job.archived),
            'border-border/60 bg-muted/20'
          )}
        >
          {job.body}
        </div>
      ) : null}

      <ScrollArea className="min-h-0 flex-1">
        <div className="space-y-0.5 p-2.5">
          {messagesLoading ? (
            <EmptyState>Loading job thread...</EmptyState>
          ) : renderedMessages.length ? (
            renderedMessages.map((item, index) => (
              <JobMessageItem
                disabled={disabled}
                index={item.message_index ?? index}
                key={`${item.id}-${index}`}
                message={item}
                onDelete={onDeleteMessage}
                onResolve={onResolveMessage}
              />
            ))
          ) : (
            <EmptyState>No thread messages yet. Send the first worker instruction below.</EmptyState>
          )}
        </div>
      </ScrollArea>

      <form className="relative shrink-0 border-t border-border/70 bg-background px-3 py-2" onSubmit={submitMessage}>
        <div className="mb-2 flex min-w-0 items-center justify-between gap-2">
          <ReplyTargetControl
            disabled={disabled}
            onTargetChange={setReplyTarget}
            participants={participants}
            target={replyTarget}
          />
          <span className="shrink-0 text-[11px] text-muted-foreground">
            Enter sends · Shift+Enter newline
          </span>
        </div>
        <div className="flex items-end gap-1.5">
          <Textarea
            className={cn(
              'max-h-32 min-h-9 flex-1 resize-none rounded-[6px] px-2 py-1.5 text-[13px]',
              starterPrefill && 'italic text-muted-foreground'
            )}
            onChange={handleMessageChange}
            onFocus={clearStarterPrefill}
            onKeyDown={handleMessageKeyDown}
            placeholder={replyTarget ? `Message @${replyTarget}...` : 'Message...'}
            ref={messageRef}
            rows={1}
            value={message}
          />
          <Button
            className="h-9 rounded-[6px] px-3 active:scale-95"
            disabled={disabled || !message.trim()}
            size="sm"
            type="submit"
          >
            <IconSend className="size-4" />
            Send
          </Button>
        </div>
      </form>
    </div>
  )
}

export function JobsDock({
  headerNavigation,
  onClose,
}: {
  headerNavigation?: ReactNode
  onClose?: () => void
}) {
  const scope = useSessionScope()
  const jobs = useJobs(scope)
  const [createOpen, setCreateOpen] = useState(false)
  const [headerTab, setHeaderTab] = useState<JobsHeaderTab>('all')

  const inThread = jobs.activeJob !== null

  const tabCounts = jobs.tabCounts

  const listJobs = useMemo(() => {
    if (headerTab === 'all' || headerTab === 'archive') return []
    return jobs.lanes.find((lane) => lane.status === headerTab)?.jobs ?? []
  }, [headerTab, jobs.lanes])

  const groupedLanes = useMemo(() => {
    if (headerTab !== 'all') return []
    return jobs.lanes
  }, [headerTab, jobs.lanes])

  const archivedListJobs = useMemo(() => {
    if (headerTab !== 'archive') return []
    return jobs.lanes.flatMap((lane) => lane.jobs)
  }, [headerTab, jobs.lanes])

  const handleHeaderTab = useCallback(
    (tab: JobsHeaderTab) => {
      setHeaderTab(tab)
      jobs.setShowArchived(tab === 'archive')
    },
    [jobs]
  )

  const handleJobStatusChange = useCallback(
    async (status: JobStatus) => {
      if (!jobs.activeJob) return
      const result = await jobs.setState(jobs.activeJob, { archived: false, status })
      if (result) setHeaderTab(status)
    },
    [jobs]
  )

  const handleJobArchive = useCallback(async () => {
    if (!jobs.activeJob || jobs.activeJob.archived) return
    const result = await jobs.setState(jobs.activeJob, { archived: true, status: 'closed' })
    if (result) {
      setHeaderTab('archive')
      jobs.selectJob(null)
    }
  }, [jobs])

  const handleResolveMessage = (
    message: JobMessage,
    resolution: 'accepted' | 'dismissed' | 'resolved',
    index: number
  ) => {
    if (!jobs.activeJob) return
    const messageIndex = message.message_index ?? index
    void jobs.resolveMessage(jobs.activeJob.id, messageIndex, resolution)
  }

  const headerDisabled = jobs.loading || jobs.saving

  return (
    <section className="flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden bg-card text-card-foreground">
      <JobsDockHeader
        activeTab={headerTab}
        counts={tabCounts}
        disabled={headerDisabled}
        headerNavigation={headerNavigation}
        inThread={inThread}
        onBack={() => jobs.selectJob(null)}
        onClose={onClose}
        onCreate={() => setCreateOpen((current) => !current)}
        onRefresh={() => void jobs.refreshJobs()}
        onTabChange={handleHeaderTab}
      />

      {jobs.notice ? (
        <div className="shrink-0 border-b border-border/50 px-3 py-1.5 text-[11px] text-muted-foreground">
          {jobs.notice}
        </div>
      ) : null}

      {jobs.error ? (
        <div className="mx-3 mt-2 shrink-0 rounded-[4px] border border-destructive/30 bg-destructive/10 px-2 py-1 text-destructive" style={typographyStyle('ui.caption')}>
          {jobs.error}
        </div>
      ) : null}

      {jobs.saving ? (
        <div className="shrink-0 px-3 py-1 text-[11px] text-muted-foreground">Saving...</div>
      ) : null}

      {!inThread && createOpen ? (
        <JobCreateForm
          disabled={jobs.saving}
          onCancel={() => setCreateOpen(false)}
          onCreate={jobs.create}
        />
      ) : null}

      <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-background">
        {inThread && jobs.activeJob ? (
          <JobThread
            disabled={jobs.saving}
            job={jobs.activeJob}
            messages={jobs.activeMessages}
            messagesLoading={jobs.messagesLoading}
            onArchive={() => void handleJobArchive()}
            onDeleteMessage={(message) => {
              if (jobs.activeJob && message.id !== undefined && message.id !== null) {
                void jobs.deleteMessage(jobs.activeJob.id, message.id)
              }
            }}
            onResolveMessage={handleResolveMessage}
            onSendMessage={(jobId, text) => jobs.sendMessage(jobId, { text })}
            onStatusChange={(status) => void handleJobStatusChange(status)}
            onUpdate={(job, input) => void jobs.update(job, input)}
          />
        ) : (
          <ScrollArea className="h-full min-h-0 flex-1">
            {jobs.loading ? (
              <div className="px-3 py-6 text-center text-[12px] text-muted-foreground">Loading jobs...</div>
            ) : headerTab === 'all' && groupedLanes.some((lane) => lane.jobs.length > 0) ? (
              <JobsGroupedList
                activeJobId={jobs.activeJobId}
                lanes={groupedLanes}
                onSelect={jobs.selectJob}
              />
            ) : listJobs.length > 0 || archivedListJobs.length > 0 ? (
              <div className="pb-2">
                {(headerTab === 'archive' ? archivedListJobs : listJobs).map((job) => (
                  <JobRow
                    active={job.id === jobs.activeJobId}
                    job={job}
                    key={job.id}
                    onSelect={jobs.selectJob}
                  />
                ))}
              </div>
            ) : (
              <button
                className="mx-2 mt-2 w-[calc(100%-1rem)] rounded-[4px] border border-dashed border-border/70 bg-muted/15 px-4 py-5 text-center transition-colors hover:border-primary/40 hover:bg-primary/5"
                onClick={() => setCreateOpen(true)}
                type="button"
              >
                <div className="text-[13px] font-semibold text-foreground">
                  {headerTab === 'archive'
                    ? 'No archived jobs'
                    : headerTab === 'all'
                      ? 'Create your first job'
                      : `No ${headerTabs.find((tab) => tab.id === headerTab)?.label.toLowerCase() ?? 'matching'} jobs`}
                </div>
                <div className="mt-1 text-[11px] text-muted-foreground">
                  {headerTab === 'archive'
                    ? 'Archived jobs will appear here.'
                    : headerTab === 'all'
                      ? 'Track work items with threaded conversations. Use @mentions to loop in agents.'
                      : 'Create a job or switch tabs to see other lanes.'}
                </div>
              </button>
            )}
          </ScrollArea>
        )}
      </div>
    </section>
  )
}
