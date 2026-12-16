'use client'

import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Clock, ExternalLink, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { Link, Navigate, useParams, useSearchParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame } from '@/components/layout/PageLayout'
import { PdoContextSidebar, useProjectNavigationContext } from '@/components/layout/PdoContextSidebar'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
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
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyTitle } from '@/components/ui/empty'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { Textarea } from '@/components/ui/textarea'
import { listAgentDefinitions } from '@/lib/agent-definitions-api'
import { APP_ROUTES } from '@/lib/app-routes'
import { errorMessage } from '@/lib/pdo-api'
import { QUERY_KEYS, QUERY_POLICY } from '@/lib/query-policy'
import {
  cancelRoutine,
  createRoutine,
  getRoutine,
  listRoutines,
  listRoutineRuns,
  runRoutine,
  updateRoutine,
  type CreateRoutineInput,
  type ProjectRoutine,
  type ProjectRoutineRun,
  type RoutineScheduleInput,
  type RoutineScope,
  type UpdateRoutineInput,
} from '@/lib/routines-api'

const DAYS = [
  { value: 0, label: 'Sun' },
  { value: 1, label: 'Mon' },
  { value: 2, label: 'Tue' },
  { value: 3, label: 'Wed' },
  { value: 4, label: 'Thu' },
  { value: 5, label: 'Fri' },
  { value: 6, label: 'Sat' },
]

type RoutineForm = {
  name: string
  instructions: string
  agentPublicId: string
  kind: 'interval' | 'daily'
  intervalMinutes: string
  hour: string
  minute: string
  days: number[]
  timezone: string
}

function browserTimezone() {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
}

function emptyForm(): RoutineForm {
  return {
    name: '',
    instructions: '',
    agentPublicId: '',
    kind: 'daily',
    intervalMinutes: '30',
    hour: '9',
    minute: '0',
    days: [],
    timezone: browserTimezone(),
  }
}

function formFromRoutine(routine: ProjectRoutine): RoutineForm {
  const schedule = routine.schedule
  return {
    name: routine.name,
    instructions: routine.instructions,
    agentPublicId: routine.agent.public_id,
    kind: schedule.kind,
    intervalMinutes: String(schedule.interval_minutes ?? 30),
    hour: String(schedule.hour ?? 9),
    minute: String(schedule.minute ?? 0),
    days: [...schedule.days],
    timezone: schedule.timezone || browserTimezone(),
  }
}

function scheduleFromForm(form: RoutineForm): RoutineScheduleInput {
  if (form.kind === 'interval') {
    return {
      kind: 'interval',
      interval_minutes: Number(form.intervalMinutes),
      timezone: form.timezone,
    }
  }
  return {
    kind: 'daily',
    hour: Number(form.hour),
    minute: Number(form.minute),
    days: form.days,
    timezone: form.timezone,
  }
}

function formatWhen(value: string | null) {
  if (!value) return 'Not yet'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

function formatSchedule(routine: ProjectRoutine) {
  const schedule = routine.schedule
  if (schedule.kind === 'interval') {
    return `Every ${schedule.interval_minutes} min · ${schedule.timezone}`
  }
  const time = `${String(schedule.hour ?? 0).padStart(2, '0')}:${String(schedule.minute ?? 0).padStart(2, '0')}`
  const days = schedule.days.length === 0
    ? 'every day'
    : schedule.days.map((day) => DAYS.find((item) => item.value === day)?.label ?? String(day)).join(', ')
  return `${time} · ${days} · ${schedule.timezone}`
}

function runLabel(run: ProjectRoutineRun) {
  if ((run.status === 'queued' || run.status === 'waiting') && run.waiting_reason === 'agent_runtime_offline') {
    return 'Waiting for runtime'
  }
  if (run.status === 'queued') return 'Queued'
  if (run.status === 'running') return 'Running'
  if (run.status === 'waiting') return 'Waiting'
  if (run.status === 'completed') return 'Completed'
  if (run.status === 'cancelled') return 'Cancelled'
  return 'Failed'
}

function StatusBadge({ status }: { status: string }) {
  const variant = status === 'active' ? 'default' : status === 'paused' ? 'secondary' : 'outline'
  return <Badge variant={variant}>{status}</Badge>
}

function FieldLabel({ children }: { children: ReactNode }) {
  return <span className="text-xs font-medium text-muted-foreground">{children}</span>
}

export default function ProjectRoutinesPage() {
  const { organizationPublicId, projectPublicId } = useParams()
  const { account, isAuthenticated } = useAuth()
  const scope = useMemo<RoutineScope>(() => ({
    organizationPublicId: organizationPublicId?.trim() ?? '',
    projectPublicId: projectPublicId?.trim() ?? '',
  }), [organizationPublicId, projectPublicId])
  const { project } = useProjectNavigationContext(scope)
  const role = project?.membership_role ?? null
  const canEdit = role === 'owner' || role === 'editor'
  if (!scope.organizationPublicId || !scope.projectPublicId) {
    return <Navigate replace to={APP_ROUTES.organizationUnavailable} />
  }
  if (!isAuthenticated || !account?.user.id) return null
  return (
    <AppShell
      stageVariant="workbench-columns"
      rail={<PdoContextSidebar page="routines" scope={scope} />}
    >
      <PageFrame className="h-full min-h-0 overflow-hidden" pageId="routines">
        <RoutinesSurface
          key={JSON.stringify([account.user.id, scope.organizationPublicId, scope.projectPublicId])}
          canEdit={canEdit}
          scope={scope}
        />
      </PageFrame>
    </AppShell>
  )
}

function RoutinesSurface({ scope, canEdit }: { scope: RoutineScope; canEdit: boolean }) {
  const queryClient = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const selectedId = searchParams.get('routine')
  const setSelectedId = (id: string | null) => {
    const next = new URLSearchParams(searchParams)
    if (id) next.set('routine', id)
    else next.delete('routine')
    setSearchParams(next, { replace: true })
  }
  const [statusFilter, setStatusFilter] = useState<'active' | 'paused' | 'cancelled' | 'all'>('all')
  const [dialogOpen, setDialogOpen] = useState(false)
  const [editing, setEditing] = useState<ProjectRoutine | null>(null)
  const [form, setForm] = useState<RoutineForm>(emptyForm)
  const [notice, setNotice] = useState('')
  const routinesQuery = useQuery({
    queryKey: QUERY_KEYS.routines.list(scope.organizationPublicId, scope.projectPublicId, statusFilter),
    queryFn: () => listRoutines(scope, statusFilter),
    ...QUERY_POLICY.default,
  })
  const agentsQuery = useQuery({
    queryKey: QUERY_KEYS.agentDefinitions.list(scope.organizationPublicId, scope.projectPublicId),
    queryFn: () => listAgentDefinitions(scope.organizationPublicId, scope.projectPublicId),
    ...QUERY_POLICY.default,
  })
  const routines = routinesQuery.data?.items ?? []
  const primaryRoom = routinesQuery.data?.primary_room ?? null
  const selected = routines.find((routine) => routine.id === selectedId) ?? routines[0] ?? null
  useEffect(() => {
    if (!selectedId && routines[0]) setSelectedId(routines[0].id)
    if (selectedId && !routines.some((routine) => routine.id === selectedId) && routines[0]) {
      setSelectedId(routines[0].id)
    }
  }, [routines, selectedId])
  const detailQuery = useQuery({
    queryKey: QUERY_KEYS.routines.detail(scope.organizationPublicId, scope.projectPublicId, selected?.id ?? ''),
    queryFn: () => getRoutine(scope, selected!.id),
    enabled: Boolean(selected?.id),
    ...QUERY_POLICY.default,
  })
  const runsQuery = useQuery({
    queryKey: QUERY_KEYS.routines.runs(scope.organizationPublicId, scope.projectPublicId, selected?.id ?? ''),
    queryFn: () => listRoutineRuns(scope, selected!.id),
    enabled: Boolean(selected?.id),
    ...QUERY_POLICY.live,
    refetchInterval: 15_000,
  })
  const agents = (agentsQuery.data?.items ?? []).filter((agent) => agent.lifecycle_state === 'published')
  const invalidate = async () => {
    await queryClient.invalidateQueries({ queryKey: ['project-routines', scope.organizationPublicId, scope.projectPublicId] })
  }
  const save = useMutation({
    mutationFn: async () => {
      const schedule = scheduleFromForm(form)
      if (editing) {
        const payload: UpdateRoutineInput = {
          name: form.name.trim(),
          instructions: form.instructions.trim(),
          agent_public_id: form.agentPublicId,
          schedule,
          status: editing.status === 'paused' ? 'paused' : 'active',
        }
        return updateRoutine(scope, editing.id, payload)
      }
      const payload: CreateRoutineInput = {
        name: form.name.trim(),
        instructions: form.instructions.trim(),
        agent_public_id: form.agentPublicId,
        schedule,
      }
      return createRoutine(scope, payload)
    },
    onSuccess: async (routine) => {
      setDialogOpen(false)
      setEditing(null)
      setNotice('')
      setSelectedId(routine.id)
      await invalidate()
    },
  })
  const run = useMutation({
    mutationFn: (routine: ProjectRoutine) => runRoutine(scope, routine.id),
    onSuccess: async (result: ProjectRoutineRun) => {
      const status = result.status === 'queued' ? 'queued' : runLabel(result).toLowerCase()
      setNotice(
        result.status === 'failed'
          ? `Routine run failed: ${result.error || result.error_code || 'unknown error'}`
          : `Routine run ${status}.`,
      )
      await invalidate()
    },
  })
  const toggle = useMutation({
    mutationFn: (routine: ProjectRoutine) =>
      updateRoutine(scope, routine.id, { status: routine.status === 'active' ? 'paused' : 'active' }),
    onSuccess: async () => {
      await invalidate()
    },
  })
  const cancel = useMutation({
    mutationFn: (routine: ProjectRoutine) => cancelRoutine(scope, routine.id),
    onSuccess: async (_result, routine) => {
      if (statusFilter !== 'all') setStatusFilter('all')
      setSelectedId(routine.id)
      setNotice(`Routine “${routine.name}” cancelled.`)
      await invalidate()
    },
  })
  const openCreate = () => {
    setEditing(null)
    setForm({ ...emptyForm(), agentPublicId: agents[0]?.public_id ?? '' })
    setNotice('')
    setDialogOpen(true)
  }
  const openEdit = (routine: ProjectRoutine) => {
    setEditing(routine)
    setForm(formFromRoutine(routine))
    setNotice('')
    setDialogOpen(true)
  }
  const detail = detailQuery.data ?? selected
  const runs: ProjectRoutineRun[] = runsQuery.data?.items ?? []
  const dialogRoom = editing?.target_room ?? primaryRoom
  const busy = save.isPending || run.isPending || toggle.isPending || cancel.isPending
  return (
    <div className="pdo-thread-workspace flex h-full min-h-0 w-full">
      <aside aria-label="Routines" className="pdo-thread-list flex w-80 shrink-0 flex-col border-r">
        <div className="pdo-thread-list-header flex shrink-0 items-center gap-2 border-b px-3 py-2">
          <Clock aria-hidden className="size-4 text-muted-foreground" />
          <Badge variant="outline">{routines.length}</Badge>
          <select
            aria-label="Filter routines"
            className="h-8 rounded-md border bg-transparent px-2 text-xs"
            value={statusFilter}
            onChange={(event) => setStatusFilter(event.target.value as typeof statusFilter)}
          >
            <option value="all">All</option>
            <option value="active">Active</option>
            <option value="paused">Paused</option>
            <option value="cancelled">Cancelled</option>
          </select>
          {canEdit && (
            <Button size="sm" onClick={openCreate} disabled={agents.length === 0}>
              <Plus aria-hidden /> New
            </Button>
          )}
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto p-2">
          {routinesQuery.isLoading ? (
            <div className="space-y-2 p-2"><Skeleton className="h-20" /><Skeleton className="h-20" /></div>
          ) : routinesQuery.isError ? (
            <Alert variant="destructive"><AlertTitle>Could not load routines</AlertTitle><AlertDescription>{errorMessage(routinesQuery.error)}</AlertDescription></Alert>
          ) : routines.length === 0 ? (
            <Empty className="border-0 p-4">
              <EmptyHeader><EmptyTitle>No routines yet</EmptyTitle><EmptyDescription>Create a recurring task for a project agent.</EmptyDescription></EmptyHeader>
              {canEdit && agents.length > 0 && <EmptyContent><Button size="sm" onClick={openCreate}>Create routine</Button></EmptyContent>}
            </Empty>
          ) : (
            <div className="space-y-1">
              {routines.map((routine) => (
                <button
                  key={routine.id}
                  type="button"
                  onClick={() => setSelectedId(routine.id)}
                  className={`w-full rounded-md border px-3 py-2 text-left ${selected?.id === routine.id ? 'bg-muted' : 'hover:bg-muted/60'}`}
                >
                  <span className="flex items-center gap-2"><span className="min-w-0 flex-1 truncate text-sm font-medium">{routine.name}</span><StatusBadge status={routine.status} /></span>
                  <span className="mt-1 block truncate text-xs text-muted-foreground">{routine.agent.name} · {formatSchedule(routine)}</span>
                  <span className="mt-1 block text-xs text-muted-foreground">Next: {formatWhen(routine.next_run_at)}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      </aside>
      <main className="flex min-w-0 flex-1 flex-col">
        {!selected ? (
          <div className="flex h-full items-center justify-center p-8 text-sm text-muted-foreground">Select a routine to see its schedule and activity.</div>
        ) : (
          <>
            <header className="flex shrink-0 flex-wrap items-start gap-3 border-b px-5 py-4">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2"><h2 className="truncate text-lg font-semibold">{detail?.name ?? selected.name}</h2><StatusBadge status={detail?.status ?? selected.status} /></div>
                <p className="mt-1 text-sm text-muted-foreground">{detail?.agent.name ?? selected.agent.name} · {formatSchedule(detail ?? selected)}</p>
              </div>
              {canEdit && (detail?.status ?? selected.status) !== 'cancelled' && <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="outline" onClick={() => run.mutate(detail ?? selected)} disabled={busy}>Run now</Button>
                <Button size="sm" variant="outline" onClick={() => toggle.mutate(detail ?? selected)} disabled={busy}>{((detail ?? selected).status === 'active') ? 'Pause' : 'Resume'}</Button>
                <Button size="sm" variant="outline" onClick={() => openEdit(detail ?? selected)} disabled={busy}>Edit</Button>
                <Button size="sm" variant="ghost" onClick={() => { if (window.confirm('Cancel this routine and stop its unfinished runs?')) cancel.mutate(detail ?? selected) }} disabled={busy}><Trash2 aria-hidden /> Cancel</Button>
              </div>}
            </header>
            <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5">
              {notice && <Alert className="mb-4"><AlertDescription>{notice}</AlertDescription></Alert>}
              {(save.error || run.error || toggle.error || cancel.error) && <Alert variant="destructive" className="mb-4"><AlertTitle>Action failed</AlertTitle><AlertDescription>{errorMessage(save.error ?? run.error ?? toggle.error ?? cancel.error)}</AlertDescription></Alert>}
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="rounded-lg border p-4"><div className="text-xs text-muted-foreground">Next run</div><div className="mt-1 text-sm font-medium">{formatWhen(detail?.next_run_at ?? selected.next_run_at)}</div></div>
                <div className="rounded-lg border p-4"><div className="text-xs text-muted-foreground">Last run</div><div className="mt-1 text-sm font-medium">{formatWhen(detail?.last_run_at ?? selected.last_run_at)}</div></div>
              </div>
              <div className="mt-5 rounded-lg border p-4">
                <div className="text-xs text-muted-foreground">Target project room</div>
                {(detail ?? selected).target_room ? <Link className="mt-1 inline-flex items-center gap-1 text-sm font-medium underline" to={(detail ?? selected).target_room!.url}>{(detail ?? selected).target_room!.title || 'Open project room'}<ExternalLink aria-hidden className="size-3" /></Link> : <div className="mt-1 text-sm text-destructive">Target room unavailable</div>}
              </div>
              <div className="mt-5">
                <div className="flex items-center gap-2"><h2 className="text-sm font-semibold">Instructions</h2></div>
                <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-muted-foreground">{(detail ?? selected).instructions}</p>
              </div>
              <div className="mt-6 flex items-center gap-2"><h2 className="text-sm font-semibold">Activity</h2><RefreshCw aria-hidden className={`size-3 text-muted-foreground ${runsQuery.isFetching ? 'animate-spin' : ''}`} /></div>
              {runs.length === 0 ? <p className="mt-2 text-sm text-muted-foreground">No runs yet.</p> : <div className="mt-2 divide-y rounded-lg border">{runs.map((entry) => (
                <div key={entry.id} className="flex flex-wrap items-center gap-2 px-4 py-3 text-sm">
                  <Badge variant={entry.status === 'completed' ? 'default' : entry.status === 'failed' ? 'destructive' : 'secondary'}>{runLabel(entry)}</Badge>
                  <span className="text-muted-foreground">{entry.trigger}</span>
                  {entry.target_room && (
                    <Link className="text-muted-foreground hover:underline" to={entry.target_room.url}>
                      {entry.target_room.title || 'Open run room'}
                    </Link>
                  )}
                  <span className="ml-auto text-xs text-muted-foreground">{formatWhen(entry.created_at)}</span>
                  {entry.error && <span className="w-full text-xs text-destructive">{entry.error}</span>}
                </div>
              ))}</div>}
            </div>
          </>
        )}
      </main>
      <RoutineDialog
        agents={agents}
        canEdit={canEdit}
        editing={editing}
        form={form}
        onChange={setForm}
        onClose={() => { setDialogOpen(false); setEditing(null) }}
        onOpenChange={setDialogOpen}
        onSave={() => save.mutate()}
        open={dialogOpen}
        pending={save.isPending}
        primaryRoom={dialogRoom}
        saveError={save.error}
      />
    </div>
  )
}

function RoutineDialog({
  open,
  onOpenChange,
  onClose,
  editing,
  form,
  onChange,
  agents,
  canEdit,
  onSave,
  pending,
  primaryRoom,
  saveError,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onClose: () => void
  editing: ProjectRoutine | null
  form: RoutineForm
  onChange: (next: RoutineForm) => void
  agents: { public_id: string; name: string; label: string }[]
  canEdit: boolean
  onSave: () => void
  pending: boolean
  primaryRoom: { session_hash: string; title: string | null; url: string } | null
  saveError: unknown
}) {
  const set = <K extends keyof RoutineForm>(key: K, value: RoutineForm[K]) => onChange({ ...form, [key]: value })
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{editing ? 'Edit routine' : 'New routine'}</DialogTitle>
          <DialogDescription>A project-scoped recurring task. It runs only in an existing project room with a governed runtime.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-4">
          <label className="grid gap-1"><FieldLabel>Name</FieldLabel><Input value={form.name} onChange={(event) => set('name', event.target.value)} maxLength={160} /></label>
          <label className="grid gap-1"><FieldLabel>Owner agent</FieldLabel>
            <select className="h-9 rounded-md border bg-transparent px-3 text-sm" value={form.agentPublicId} onChange={(event) => set('agentPublicId', event.target.value)}>
              <option value="">Select a published project agent</option>
              {agents.map((agent) => <option key={agent.public_id} value={agent.public_id}>{agent.label || agent.name}</option>)}
            </select>
          </label>
          <label className="grid gap-1"><FieldLabel>Instructions</FieldLabel><Textarea rows={6} value={form.instructions} onChange={(event) => set('instructions', event.target.value)} maxLength={20_000} /></label>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="grid gap-1"><FieldLabel>Schedule</FieldLabel>
              <select className="h-9 rounded-md border bg-transparent px-3 text-sm" value={form.kind} onChange={(event) => set('kind', event.target.value as 'interval' | 'daily')}>
                <option value="daily">Daily</option><option value="interval">Every N minutes</option>
              </select>
            </label>
            {form.kind === 'interval' ? <label className="grid gap-1"><FieldLabel>Minutes (1–1440)</FieldLabel><Input type="number" min={1} max={1440} value={form.intervalMinutes} onChange={(event) => set('intervalMinutes', event.target.value)} /></label> : <div className="grid grid-cols-2 gap-2">
              <label className="grid gap-1"><FieldLabel>Hour</FieldLabel><Input type="number" min={0} max={23} value={form.hour} onChange={(event) => set('hour', event.target.value)} /></label>
              <label className="grid gap-1"><FieldLabel>Minute</FieldLabel><Input type="number" min={0} max={59} value={form.minute} onChange={(event) => set('minute', event.target.value)} /></label>
            </div>}
          </div>
          {form.kind === 'daily' && <div className="grid gap-2"><FieldLabel>Days (empty means every day)</FieldLabel><div className="flex flex-wrap gap-2">{DAYS.map((day) => <label key={day.value} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={form.days.includes(day.value)} onChange={(event) => set('days', event.target.checked ? [...form.days, day.value].sort() : form.days.filter((value) => value !== day.value))} />{day.label}</label>)}</div></div>}
          <label className="grid gap-1"><FieldLabel>IANA timezone</FieldLabel><Input value={form.timezone} onChange={(event) => set('timezone', event.target.value)} placeholder="America/Phoenix" /></label>
          <div className="grid gap-1">
            <FieldLabel>Target project room</FieldLabel>
            {primaryRoom ? (
              <div className="rounded-md border px-3 py-2 text-sm">
                <div className="font-medium">{primaryRoom.title || 'Primary project room'}</div>
                <div className="mt-1 break-all text-xs text-muted-foreground">{primaryRoom.url}</div>
              </div>
            ) : (
              <Alert variant="destructive">
                <AlertTitle>No eligible project room</AlertTitle>
                <AlertDescription>Open the project room and attach a repository before creating a routine.</AlertDescription>
              </Alert>
            )}
          </div>
          {agents.length === 0 && <Alert><AlertTitle>No published agents</AlertTitle><AlertDescription>Publish a project agent before creating a routine.</AlertDescription></Alert>}
          {saveError ? <Alert variant="destructive"><AlertDescription>{errorMessage(saveError)}</AlertDescription></Alert> : null}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={pending}>Cancel</Button>
          <Button onClick={onSave} disabled={!canEdit || pending || !primaryRoom || !form.name.trim() || !form.instructions.trim() || !form.agentPublicId || agents.length === 0}>{pending ? 'Saving…' : 'Save routine'}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
