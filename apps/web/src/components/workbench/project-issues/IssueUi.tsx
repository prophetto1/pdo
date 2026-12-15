/**
 * Shared issue primitives.
 *
 * Port of OpenAgents `workspace/frontend/components/issues/issue-ui.tsx`
 * (Apache-2.0, commit 4d8890c382ae0951ee29090ace8d292232099a3c), trimmed to the
 * parts PDO has an API for: the status icon and labels, an initials avatar, and
 * a compact time label. Unread signals, agent avatars and author resolution from
 * workspace state are omitted because PDO does not carry them.
 */
import { CheckCircle2, CircleDot, CircleDashed, CirclePause, type LucideIcon } from 'lucide-react'

import { cn } from '@/lib/cn'
import type { IssueStatus } from '@/lib/project-issues-api'

export const STATUS_ORDER: IssueStatus[] = ['open', 'in_progress', 'paused', 'closed']

export const STATUS_LABELS: Record<IssueStatus, string> = {
  open: 'Open',
  in_progress: 'In progress',
  paused: 'Paused',
  closed: 'Closed',
}

const STATUS_ICONS: Record<IssueStatus, LucideIcon> = {
  open: CircleDot,
  in_progress: CircleDashed,
  paused: CirclePause,
  closed: CheckCircle2,
}

export function StatusIcon({ status, className }: { status: IssueStatus; className?: string }) {
  const Icon = STATUS_ICONS[status] ?? CircleDot
  return (
    <Icon
      aria-hidden
      className={cn(
        'size-4 shrink-0',
        status === 'closed' ? 'text-success' : 'text-muted-foreground',
        className,
      )}
    />
  )
}

const AVATAR_SIZES: Record<number, string> = {
  18: 'size-[18px] text-[9px]',
  20: 'size-5 text-[10px]',
  24: 'size-6 text-[10px]',
}

/** Initials avatar; PDO has no avatar image pipeline for people yet. */
export function IssueAvatar({ name, size = 18 }: { name: string; size?: number }) {
  const initials = (name || '?')
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? '')
    .join('')
  return (
    <span
      aria-hidden
      className={cn(
        'inline-flex shrink-0 items-center justify-center rounded-full bg-muted font-medium text-muted-foreground',
        AVATAR_SIZES[size] ?? AVATAR_SIZES[18],
      )}
    >
      {initials || '?'}
    </span>
  )
}

/** "3d", "2h", "just now" — the donor's compact UTC-ish label. */
export function relativeTime(iso: string): string {
  const then = new Date(iso).getTime()
  if (Number.isNaN(then)) return ''
  const seconds = Math.max(0, Math.round((Date.now() - then) / 1000))
  if (seconds < 60) return 'just now'
  const minutes = Math.round(seconds / 60)
  if (minutes < 60) return `${minutes}m`
  const hours = Math.round(minutes / 60)
  if (hours < 24) return `${hours}h`
  const days = Math.round(hours / 24)
  if (days < 30) return `${days}d`
  return new Date(iso).toISOString().slice(0, 10)
}

export function shortDate(iso: string | null): string {
  return iso ? iso.slice(0, 10) : '—'
}
