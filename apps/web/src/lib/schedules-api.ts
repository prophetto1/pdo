import { pdoJson } from '@/lib/pdo-api'
import type { PdoSchedule } from '@/hooks/use-pdo-room'

export type CreateScheduleInput = {
  channel: string
  created_by?: string
  one_shot?: boolean
  prompt: string
  send_at_date?: string
  spec: string
  targets: string[]
}

export function createSchedule(input: CreateScheduleInput) {
  return pdoJson<PdoSchedule>('/api/schedules', {
    body: JSON.stringify({
      channel: input.channel,
      created_by: input.created_by ?? 'user',
      one_shot: input.one_shot ?? false,
      prompt: input.prompt,
      send_at_date: input.send_at_date,
      spec: input.spec,
      targets: input.targets,
    }),
    method: 'POST',
  })
}

export function toggleSchedule(scheduleId: string) {
  return pdoJson<PdoSchedule>(`/api/schedules/${encodeURIComponent(scheduleId)}/toggle`, {
    method: 'PATCH',
  })
}

export function deleteSchedule(scheduleId: string) {
  return pdoJson<{ ok: true }>(`/api/schedules/${encodeURIComponent(scheduleId)}`, {
    method: 'DELETE',
  })
}
