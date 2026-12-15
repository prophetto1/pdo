'use client'

import { type FormEvent, useMemo, useState } from 'react'
import {
  IconCalendarTime,
  IconChevronDown,
  IconPlayerPause,
  IconPlayerPlay,
  IconTrash,
} from '@tabler/icons-react'

/** Phosphor timer — schedule control in the composer pill. */
function PhosphorTimerIcon({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      fill="currentColor"
      height="16"
      viewBox="0 0 256 256"
      width="16"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="M128,44a96,96,0,1,0,96,96A96.11,96.11,0,0,0,128,44Zm0,168a72,72,0,1,1,72-72A72.08,72.08,0,0,1,128,212ZM164.49,99.51a12,12,0,0,1,0,17l-28,28a12,12,0,0,1-17-17l28-28A12,12,0,0,1,164.49,99.51ZM92,16A12,12,0,0,1,104,4h48a12,12,0,0,1,0,24H104A12,12,0,0,1,92,16Z" />
    </svg>
  )
}

import type { PdoSchedule } from '@/hooks/use-pdo-room'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Popover,
  PopoverContent,
  PopoverHeader,
  PopoverTitle,
  PopoverTrigger,
} from '@/components/ui/popover'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea'
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import { cn } from '@/lib/cn'
import { createSchedule, deleteSchedule, toggleSchedule } from '@/lib/schedules-api'

type ScheduleMessageButtonProps = {
  channel: string
  className?: string
  composerText: string
  onScheduled?: (schedule: PdoSchedule) => void
}

type ScheduleStripProps = {
  className?: string
  schedules: PdoSchedule[]
}

function pad(value: number) {
  return String(value).padStart(2, '0')
}

function futureDateParts() {
  const date = new Date()
  date.setMinutes(date.getMinutes() + 2)

  return {
    date: `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`,
    time: `${pad(date.getHours())}:${pad(date.getMinutes())}`,
  }
}

function unique(values: string[]) {
  return Array.from(new Set(values))
}

function extractMentionTargets(value: string) {
  return unique(
    Array.from(value.matchAll(/@([A-Za-z0-9_-]+)/g))
      .map((match) => match[1])
      .filter(Boolean)
  )
}

function parseTargetInput(value: string) {
  return unique(
    value
      .split(/[,\s]+/)
      .map((target) => target.trim().replace(/^@/, ''))
      .filter(Boolean)
  )
}

function stripMentions(value: string) {
  return value.replace(/@[A-Za-z0-9_-]+/g, '').trim()
}

function intervalSpec(value: string, unit: string) {
  const amount = Math.max(1, Number.parseInt(value, 10) || 1)
  const suffix = unit === 'minutes' ? 'm' : unit === 'hours' ? 'h' : 'd'
  return `every ${amount}${suffix}`
}

function formatNextRun(timestamp?: number) {
  if (!timestamp) return ''
  const diffMs = timestamp * 1000 - Date.now()
  if (diffMs < 0) return 'due now'
  if (diffMs < 60_000) return '<1m'
  if (diffMs < 3_600_000) return `${Math.ceil(diffMs / 60_000)}m`
  if (diffMs < 86_400_000) {
    const hours = Math.floor(diffMs / 3_600_000)
    const minutes = Math.ceil((diffMs % 3_600_000) / 60_000)
    return minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`
  }
  return new Date(timestamp * 1000).toLocaleDateString(undefined, {
    day: 'numeric',
    month: 'short',
  })
}

function formatScheduleInterval(schedule: PdoSchedule) {
  if (schedule.one_shot) {
    return schedule.next_run
      ? `once at ${new Date(schedule.next_run * 1000).toLocaleTimeString([], {
          hour: 'numeric',
          minute: '2-digit',
        })}`
      : 'once'
  }

  if (schedule.daily_at) {
    return `daily at ${schedule.daily_at}`
  }

  const seconds = schedule.interval_seconds || 0
  if (seconds < 3_600) return `every ${Math.max(1, Math.round(seconds / 60))}m`
  if (seconds < 86_400) return `every ${Math.round(seconds / 3_600)}h`
  return `every ${Math.round(seconds / 86_400)}d`
}

export function ScheduleMessageButton({
  channel,
  className,
  composerText,
  onScheduled,
}: ScheduleMessageButtonProps) {
  const defaults = useMemo(() => futureDateParts(), [])
  const [open, setOpen] = useState(false)
  const [message, setMessage] = useState('')
  const [targets, setTargets] = useState('')
  const [recurring, setRecurring] = useState(false)
  const [date, setDate] = useState(defaults.date)
  const [time, setTime] = useState(defaults.time)
  const [intervalValue, setIntervalValue] = useState('1')
  const [intervalUnit, setIntervalUnit] = useState('hours')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  const parsedTargets = useMemo(() => parseTargetInput(targets), [targets])
  const prompt = stripMentions(message)
  const canSubmit =
    !saving &&
    prompt.length > 0 &&
    parsedTargets.length > 0 &&
    (recurring || (date.length > 0 && time.length > 0))

  const handleOpenChange = (nextOpen: boolean) => {
    if (nextOpen) {
      const mentionTargets = extractMentionTargets(composerText)
      setMessage((current) => current || stripMentions(composerText))
      setTargets((current) => current || mentionTargets.join(', '))
      setError('')
    }
    setOpen(nextOpen)
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError('')

    if (!prompt) {
      setError('Type a message first.')
      return
    }

    if (parsedTargets.length === 0) {
      setError('Add at least one target.')
      return
    }

    setSaving(true)
    try {
      const schedule = await createSchedule({
        channel,
        created_by: 'user',
        one_shot: !recurring,
        prompt,
        send_at_date: recurring ? undefined : date,
        spec: recurring ? intervalSpec(intervalValue, intervalUnit) : `daily at ${time}`,
        targets: parsedTargets,
      })
      setOpen(false)
      setMessage('')
      setTargets('')
      onScheduled?.(schedule)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to schedule message.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Popover onOpenChange={handleOpenChange} open={open}>
      <Tooltip>
        <TooltipTrigger asChild>
          <PopoverTrigger asChild>
            <Button
              aria-label="Schedule a message"
              className={cn('size-8 rounded-[5px]', className)}
              size="icon-sm"
              type="button"
              variant="ghost"
            >
              <PhosphorTimerIcon className="size-4" />
            </Button>
          </PopoverTrigger>
        </TooltipTrigger>
        <TooltipContent sideOffset={6}>
          Schedule a message
        </TooltipContent>
      </Tooltip>
      <PopoverContent align="start" className="w-[340px] p-3">
        <form className="grid gap-3" onSubmit={handleSubmit}>
          <PopoverHeader>
            <PopoverTitle>Schedule message</PopoverTitle>
          </PopoverHeader>

          <div className="grid gap-1.5">
            <Label htmlFor="schedule-message">Message</Label>
            <Textarea
              className="min-h-20 resize-none"
              id="schedule-message"
              onChange={(event) => setMessage(event.currentTarget.value)}
              value={message}
            />
          </div>

          <div className="grid gap-1.5">
            <Label htmlFor="schedule-targets">Targets</Label>
            <Input
              id="schedule-targets"
              onChange={(event) => setTargets(event.currentTarget.value)}
              placeholder="codex, claude"
              value={targets}
            />
          </div>

          <div className="flex items-center justify-between rounded-md border border-border px-3 py-2">
            <Label className="text-sm" htmlFor="schedule-recurring">
              Recurring
            </Label>
            <Switch
              checked={recurring}
              id="schedule-recurring"
              onCheckedChange={setRecurring}
              size="sm"
            />
          </div>

          {recurring ? (
            <div className="grid grid-cols-[1fr_120px] gap-2">
              <div className="grid gap-1.5">
                <Label htmlFor="schedule-interval-value">Every</Label>
                <Input
                  id="schedule-interval-value"
                  min={1}
                  onChange={(event) => setIntervalValue(event.currentTarget.value)}
                  type="number"
                  value={intervalValue}
                />
              </div>
              <div className="grid gap-1.5">
                <Label>Unit</Label>
                <Select onValueChange={setIntervalUnit} value={intervalUnit}>
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="minutes">Minutes</SelectItem>
                    <SelectItem value="hours">Hours</SelectItem>
                    <SelectItem value="days">Days</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
          ) : (
            <div className="grid grid-cols-2 gap-2">
              <div className="grid gap-1.5">
                <Label htmlFor="schedule-date">Date</Label>
                <Input
                  id="schedule-date"
                  onChange={(event) => setDate(event.currentTarget.value)}
                  type="date"
                  value={date}
                />
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="schedule-time">Time</Label>
                <Input
                  id="schedule-time"
                  onChange={(event) => setTime(event.currentTarget.value)}
                  type="time"
                  value={time}
                />
              </div>
            </div>
          )}

          {error ? (
            <p className="text-xs text-destructive" role="alert">
              {error}
            </p>
          ) : null}

          <div className="flex justify-end gap-2">
            <Button onClick={() => setOpen(false)} size="sm" type="button" variant="ghost">
              Cancel
            </Button>
            <Button disabled={!canSubmit} size="sm" type="submit">
              {saving ? 'Scheduling...' : 'Schedule'}
            </Button>
          </div>
        </form>
      </PopoverContent>
    </Popover>
  )
}

export function ScheduleStrip({ className, schedules }: ScheduleStripProps) {
  const [expanded, setExpanded] = useState(false)
  const [error, setError] = useState('')

  if (schedules.length === 0) {
    return null
  }

  const activeSchedules = schedules.filter((schedule) => schedule.active !== false)
  const firstSchedule = schedules[0]
  const singleSchedule = schedules.length === 1 ? firstSchedule : null
  const summary = singleSchedule
    ? `${singleSchedule.targets.map((target) => `@${target}`).join(', ')} "${singleSchedule.prompt}"`
    : `${activeSchedules.length} active, ${schedules.length - activeSchedules.length} paused`
  const nextRun = singleSchedule
    ? formatNextRun(singleSchedule.next_run)
    : formatNextRun(
        activeSchedules
          .map((schedule) => schedule.next_run)
          .filter((value): value is number => typeof value === 'number')
          .sort((a, b) => a - b)[0]
      )

  const handleToggle = async (scheduleId: string) => {
    setError('')
    try {
      await toggleSchedule(scheduleId)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update schedule.')
    }
  }

  const handleDelete = async (scheduleId: string) => {
    setError('')
    try {
      await deleteSchedule(scheduleId)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to delete schedule.')
    }
  }

  return (
    <div
      className={cn(
        'rounded-md border border-border bg-muted/35 px-3 py-2 text-xs text-muted-foreground',
        className
      )}
    >
      <div className="flex min-w-0 items-center gap-2">
        <IconCalendarTime className="size-4 shrink-0" />
        <span className="min-w-0 truncate font-medium text-foreground">{summary}</span>
        <span className="shrink-0">
          {formatScheduleInterval(firstSchedule)}
          {nextRun ? ` - next ${nextRun}` : ''}
        </span>
        {singleSchedule ? (
          <div className="ml-auto flex shrink-0 items-center gap-1">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  aria-label={singleSchedule.active === false ? 'Resume schedule' : 'Pause schedule'}
                  onClick={() => void handleToggle(singleSchedule.id)}
                  size="icon-xs"
                  type="button"
                  variant="ghost"
                >
                  {singleSchedule.active === false ? (
                    <IconPlayerPlay className="size-3" />
                  ) : (
                    <IconPlayerPause className="size-3" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent>
                {singleSchedule.active === false ? 'Resume schedule' : 'Pause schedule'}
              </TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  aria-label="Delete schedule"
                  onClick={() => void handleDelete(singleSchedule.id)}
                  size="icon-xs"
                  type="button"
                  variant="ghost"
                >
                  <IconTrash className="size-3" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Delete schedule</TooltipContent>
            </Tooltip>
          </div>
        ) : (
          <Button
            className="ml-auto h-6 px-2 text-xs"
            onClick={() => setExpanded((current) => !current)}
            size="xs"
            type="button"
            variant="ghost"
          >
            {expanded ? 'Hide' : 'See all'}
            <IconChevronDown className={cn('size-3 transition-transform', expanded && 'rotate-180')} />
          </Button>
        )}
      </div>

      {error ? (
        <p className="mt-1 text-xs text-destructive" role="alert">
          {error}
        </p>
      ) : null}

      {expanded ? (
        <div className="mt-2 grid gap-1 border-t border-border pt-2">
          {schedules.map((schedule) => (
            <div className="grid grid-cols-[1fr_auto_auto] items-center gap-2" key={schedule.id}>
              <span className="min-w-0 truncate">
                {schedule.targets.map((target) => `@${target}`).join(', ')} {schedule.prompt}
              </span>
              <span>{formatScheduleInterval(schedule)}</span>
              <div className="flex items-center gap-1">
                <Button
                  aria-label={schedule.active === false ? 'Resume schedule' : 'Pause schedule'}
                  onClick={() => void handleToggle(schedule.id)}
                  size="icon-xs"
                  type="button"
                  variant="ghost"
                >
                  {schedule.active === false ? (
                    <IconPlayerPlay className="size-3" />
                  ) : (
                    <IconPlayerPause className="size-3" />
                  )}
                </Button>
                <Button
                  aria-label="Delete schedule"
                  onClick={() => void handleDelete(schedule.id)}
                  size="icon-xs"
                  type="button"
                  variant="ghost"
                >
                  <IconTrash className="size-3" />
                </Button>
              </div>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  )
}
