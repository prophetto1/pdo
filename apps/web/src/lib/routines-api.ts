/** Project-scoped routines API client. */
import { pdoJson } from '@/lib/pdo-api'

export type RoutineStatus = 'active' | 'paused' | 'cancelled'
export type RoutineRunStatus = 'queued' | 'running' | 'waiting' | 'completed' | 'failed' | 'cancelled'

export type RoutineScope = {
  organizationPublicId: string
  projectPublicId: string
}

export type RoutineSchedule = {
  kind: 'interval' | 'daily'
  interval_minutes: number | null
  hour: number | null
  minute: number | null
  days: number[]
  timezone: string
}

export type RoutineAgent = {
  public_id: string
  name: string
  label: string
}

export type RoutineTargetRoom = {
  session_hash: string
  title: string | null
  url: string
}

export type ProjectRoutine = {
  id: string
  name: string
  instructions: string
  agent: RoutineAgent
  target_room: RoutineTargetRoom | null
  schedule: RoutineSchedule
  status: RoutineStatus
  next_run_at: string | null
  last_run_at: string | null
  last_error: string
  created_at: string
  updated_at: string
}

export type ProjectRoutineRun = {
  id: string
  status: RoutineRunStatus
  waiting_reason: string
  trigger: 'schedule' | 'manual'
  error_code: string
  error: string
  scheduled_for: string | null
  created_at: string
  dispatched_at: string | null
  delivered_at: string | null
  completed_at: string | null
  expires_at: string | null
  target_room: RoutineTargetRoom | null
  delivery_id: string | null
}

export type ProjectRoutineDetail = ProjectRoutine & {
  recent_runs: ProjectRoutineRun[]
}

export type ProjectRoutineList = {
  items: ProjectRoutine[]
  primary_room: RoutineTargetRoom | null
}

export type ProjectRoutineRunList = {
  items: ProjectRoutineRun[]
}

export type RoutineScheduleInput = {
  kind: 'interval' | 'daily'
  interval_minutes?: number | null
  hour?: number | null
  minute?: number | null
  days?: number[]
  timezone?: string
}

export type CreateRoutineInput = {
  name: string
  instructions: string
  agent_public_id: string
  target_chat_session_id?: string | null
  schedule: RoutineScheduleInput
}

export type UpdateRoutineInput = {
  name?: string
  instructions?: string
  agent_public_id?: string
  target_chat_session_id?: string | null
  schedule?: RoutineScheduleInput
  status?: 'active' | 'paused'
}

function projectRoutinesPath(
  organizationPublicId: string,
  projectPublicId: string,
  suffix = '',
) {
  return `/api/o/${encodeURIComponent(organizationPublicId)}/projects/${encodeURIComponent(
    projectPublicId,
  )}/routines${suffix}`
}

function routinePath(
  organizationPublicId: string,
  projectPublicId: string,
  routineId: string,
  suffix = '',
) {
  return projectRoutinesPath(
    organizationPublicId,
    projectPublicId,
    `/${encodeURIComponent(routineId)}${suffix}`,
  )
}

export function listRoutines(
  scope: RoutineScope,
  status?: 'active' | 'paused' | 'cancelled' | 'all',
) {
  const suffix = status ? `?status=${encodeURIComponent(status)}` : ''
  return pdoJson<ProjectRoutineList>(
    projectRoutinesPath(scope.organizationPublicId, scope.projectPublicId, suffix),
  )
}

export function getRoutine(scope: RoutineScope, routineId: string) {
  return pdoJson<ProjectRoutineDetail>(
    routinePath(scope.organizationPublicId, scope.projectPublicId, routineId),
  )
}

export function createRoutine(scope: RoutineScope, input: CreateRoutineInput) {
  return pdoJson<ProjectRoutine>(
    projectRoutinesPath(scope.organizationPublicId, scope.projectPublicId),
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(input),
    },
  )
}

export function updateRoutine(
  scope: RoutineScope,
  routineId: string,
  input: UpdateRoutineInput,
) {
  return pdoJson<ProjectRoutine>(
    routinePath(scope.organizationPublicId, scope.projectPublicId, routineId),
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(input),
    },
  )
}

export function cancelRoutine(scope: RoutineScope, routineId: string) {
  return pdoJson<void>(
    routinePath(scope.organizationPublicId, scope.projectPublicId, routineId),
    { method: 'DELETE' },
  )
}

export function runRoutine(scope: RoutineScope, routineId: string) {
  return pdoJson<ProjectRoutineRun>(
    routinePath(scope.organizationPublicId, scope.projectPublicId, routineId, '/run'),
    {
      method: 'POST',
      headers: { 'Idempotency-Key': crypto.randomUUID() },
    },
  )
}

export function listRoutineRuns(scope: RoutineScope, routineId: string) {
  return pdoJson<ProjectRoutineRunList>(
    routinePath(scope.organizationPublicId, scope.projectPublicId, routineId, '/runs'),
  )
}
