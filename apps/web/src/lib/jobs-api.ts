import type {
  CreateJobInput,
  CreateJobMessageInput,
  JobMessage,
  JobRecord,
  JobStatus,
  UpdateJobInput,
} from '@/types/jobs'
import { pdoJson } from '@/lib/pdo-api'
import { scopedApiPath, type ClientSessionScope } from '@/lib/session-scope'

function jobPath(path: string, scope: ClientSessionScope) {
  return scopedApiPath(path, scope)
}

export function listJobs(scope: ClientSessionScope, params: { channel?: string; status?: JobStatus } = {}) {
  const query = new URLSearchParams()
  if (params.channel) query.set('channel', params.channel)
  if (params.status) query.set('status', params.status)
  const suffix = query.toString()
  return pdoJson<JobRecord[]>(
    jobPath(`/api/jobs${suffix ? `?${suffix}` : ''}`, scope)
  )
}

export function createJob(scope: ClientSessionScope, input: CreateJobInput) {
  return pdoJson<JobRecord>(jobPath('/api/jobs', scope), {
    body: JSON.stringify({
      assignee: input.assignee ?? '',
      body: input.body ?? '',
      channel: input.channel ?? 'general',
      created_by: 'user',
      title: input.title,
      type: input.type ?? 'job',
    }),
    method: 'POST',
  })
}

export function updateJob(scope: ClientSessionScope, jobId: number, input: UpdateJobInput) {
  return pdoJson<JobRecord>(jobPath(`/api/jobs/${jobId}`, scope), {
    body: JSON.stringify(input),
    method: 'PATCH',
  })
}

export function reorderJobs(
  scope: ClientSessionScope,
  input: { ordered_ids: number[]; status: JobStatus }
) {
  return pdoJson<{ ok: true; updated: number }>(jobPath('/api/jobs/reorder', scope), {
    body: JSON.stringify(input),
    method: 'POST',
  })
}

export function listJobMessages(scope: ClientSessionScope, jobId: number) {
  return pdoJson<JobMessage[]>(jobPath(`/api/jobs/${jobId}/messages`, scope))
}

export function postJobMessage(
  scope: ClientSessionScope,
  jobId: number,
  input: CreateJobMessageInput
) {
  return pdoJson<JobMessage>(jobPath(`/api/jobs/${jobId}/messages`, scope), {
    body: JSON.stringify({
      attachments: input.attachments ?? [],
      sender: input.sender ?? 'user',
      text: input.text,
      type: input.type ?? 'chat',
    }),
    method: 'POST',
  })
}

export function deleteJobMessage(scope: ClientSessionScope, jobId: number, messageId: number) {
  return pdoJson<{ ok: true; job_id: number; message_id: number }>(
    jobPath(`/api/jobs/${jobId}/messages/${messageId}`, scope),
    { method: 'DELETE' }
  )
}

export function resolveJobMessage(
  scope: ClientSessionScope,
  jobId: number,
  messageIndex: number,
  resolution: 'accepted' | 'dismissed' | 'resolved'
) {
  return pdoJson<{ ok: true; resolution: string }>(
    jobPath(`/api/jobs/${jobId}/messages/${messageIndex}/resolve`, scope),
    {
      body: JSON.stringify({ resolution }),
      method: 'POST',
    }
  )
}

export function deleteJob(scope: ClientSessionScope, jobId: number, permanent = false) {
  return pdoJson<JobRecord>(
    jobPath(`/api/jobs/${jobId}${permanent ? '?permanent=true' : ''}`, scope),
    { method: 'DELETE' }
  )
}
