import { useCallback, useEffect, useMemo, useState } from 'react'

import {
  createJob,
  deleteJob,
  deleteJobMessage,
  listJobMessages,
  listJobs,
  postJobMessage,
  reorderJobs,
  resolveJobMessage,
  updateJob,
} from '@/lib/jobs-api'
import type {
  CreateJobInput,
  CreateJobMessageInput,
  JobMessage,
  JobRecord,
  JobStatus,
  UpdateJobInput,
} from '@/types/jobs'
import type { ClientSessionScope } from '@/lib/session-scope'

const jobStatuses: JobStatus[] = ['todo', 'active', 'closed']

function normalizeStatus(value: string | undefined): JobStatus {
  if (value === 'active' || value === 'closed' || value === 'todo') return value
  if (value === 'done') return 'active'
  return 'todo'
}

function normalizeJob(job: JobRecord): JobRecord {
  return {
    ...job,
    archived: Boolean(job.archived),
    status: normalizeStatus(job.status),
    version: Number(job.version || 1),
  }
}

function conflictText(error: unknown) {
  return error instanceof Error && error.message === 'version_conflict'
    ? 'That job changed elsewhere. The latest state was reloaded.'
    : ''
}

export function useJobs(scope: ClientSessionScope) {
  const [jobs, setJobs] = useState<JobRecord[]>([])
  const [messagesByJob, setMessagesByJob] = useState<Record<number, JobMessage[]>>({})
  const [activeJobId, setActiveJobId] = useState<number | null>(null)
  const [showArchived, setShowArchived] = useState(false)
  const [loading, setLoading] = useState(true)
  const [messagesLoading, setMessagesLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const refreshJobs = useCallback(async () => {
    setError('')
    setLoading(true)
    try {
      const nextJobs = (await listJobs(scope)).map(normalizeJob)
      setJobs(nextJobs)
      setActiveJobId((current) =>
        current && nextJobs.some((job) => job.id === current) ? current : null
      )
      return nextJobs
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load jobs.')
      return []
    } finally {
      setLoading(false)
    }
  }, [scope])

  const refreshMessages = useCallback(
    async (jobId: number) => {
      setMessagesLoading(true)
      try {
        const messages = await listJobMessages(scope, jobId)
        setMessagesByJob((current) => ({ ...current, [jobId]: messages }))
        return messages
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Failed to load job messages.')
        return []
      } finally {
        setMessagesLoading(false)
      }
    },
    [scope]
  )

  useEffect(() => {
    void refreshJobs()
  }, [refreshJobs])

  useEffect(() => {
    if (activeJobId) void refreshMessages(activeJobId)
  }, [activeJobId, refreshMessages])

  const withMutation = useCallback(
    async <T,>(operation: () => Promise<T>, options: { refreshMessagesFor?: number } = {}) => {
      setSaving(true)
      setError('')
      setNotice('')
      try {
        const result = await operation()
        const nextJobs = await refreshJobs()
        if (options.refreshMessagesFor) {
          await refreshMessages(options.refreshMessagesFor)
        }
        return { jobs: nextJobs, result }
      } catch (err) {
        const conflict = conflictText(err)
        if (conflict) {
          setNotice(conflict)
          await refreshJobs()
        } else {
          setError(err instanceof Error ? err.message : 'Job action failed.')
        }
        return null
      } finally {
        setSaving(false)
      }
    },
    [refreshJobs, refreshMessages]
  )

  const create = useCallback(
    async (input: CreateJobInput) => {
      const response = await withMutation(() => createJob(scope, input))
      if (response?.result?.id) {
        setActiveJobId(response.result.id)
      }
      return response?.result ?? null
    },
    [scope, withMutation]
  )

  const update = useCallback(
    (job: JobRecord, input: Omit<UpdateJobInput, 'version'>) =>
      withMutation(() => updateJob(scope, job.id, { ...input, version: job.version })),
    [scope, withMutation]
  )

  const archive = useCallback(
    (job: JobRecord, archived: boolean) =>
      update(job, archived ? { archived: true, status: 'closed' } : { archived: false }),
    [update]
  )

  const setState = useCallback(
    (job: JobRecord, input: { archived?: boolean; status?: JobStatus }) =>
      withMutation(() => updateJob(scope, job.id, { ...input, version: job.version })),
    [scope, withMutation]
  )

  const remove = useCallback(
    (job: JobRecord, permanent = false) =>
      withMutation(() => deleteJob(scope, job.id, permanent)),
    [scope, withMutation]
  )

  const moveWithinStatus = useCallback(
    (job: JobRecord, direction: -1 | 1) => {
      const lane = jobs
        .filter((item) => item.status === job.status && item.archived === job.archived)
        .sort((a, b) => (a.sort_order ?? 0) - (b.sort_order ?? 0) || a.id - b.id)
      const index = lane.findIndex((item) => item.id === job.id)
      const nextIndex = index + direction
      if (index < 0 || nextIndex < 0 || nextIndex >= lane.length) return Promise.resolve(null)
      const ordered = [...lane]
      const [moved] = ordered.splice(index, 1)
      ordered.splice(nextIndex, 0, moved)
      return withMutation(() => reorderJobs(scope, {
        ordered_ids: ordered.map((item) => item.id),
        status: job.status,
      }))
    },
    [jobs, scope, withMutation]
  )

  const sendMessage = useCallback(
    (jobId: number, input: CreateJobMessageInput) =>
      withMutation(() => postJobMessage(scope, jobId, input), { refreshMessagesFor: jobId }),
    [scope, withMutation]
  )

  const deleteMessage = useCallback(
    (jobId: number, messageId: number) =>
      withMutation(() => deleteJobMessage(scope, jobId, messageId), { refreshMessagesFor: jobId }),
    [scope, withMutation]
  )

  const resolveMessage = useCallback(
    (jobId: number, messageIndex: number, resolution: 'accepted' | 'dismissed' | 'resolved') =>
      withMutation(() => resolveJobMessage(scope, jobId, messageIndex, resolution), {
        refreshMessagesFor: jobId,
      }),
    [scope, withMutation]
  )

  const lanes = useMemo(() => {
    return jobStatuses.map((status) => ({
      jobs: jobs
        .filter((job) => job.status === status)
        .filter((job) => job.archived === showArchived)
        .sort((a, b) => (a.sort_order ?? 0) - (b.sort_order ?? 0) || a.id - b.id),
      status,
    }))
  }, [jobs, showArchived])

  const activeJob = jobs.find((job) => job.id === activeJobId) ?? null
  const activeMessages = activeJobId ? messagesByJob[activeJobId] ?? [] : []
  const archivedCount = jobs.filter((job) => job.archived).length

  const tabCounts = useMemo(() => {
    const nonArchived = jobs.filter((job) => !job.archived)
    return {
      all: nonArchived.length,
      todo: nonArchived.filter((job) => job.status === 'todo').length,
      active: nonArchived.filter((job) => job.status === 'active').length,
      closed: nonArchived.filter((job) => job.status === 'closed').length,
      archive: archivedCount,
    }
  }, [archivedCount, jobs])

  return {
    activeJob,
    activeJobId,
    activeMessages,
    archive,
    archivedCount,
    create,
    deleteMessage,
    error,
    lanes,
    loading,
    messagesLoading,
    moveWithinStatus,
    notice,
    refreshJobs,
    refreshMessages,
    remove,
    resolveMessage,
    saving,
    selectJob: setActiveJobId,
    sendMessage,
    setShowArchived,
    setState,
    showArchived,
    tabCounts,
    update,
  }
}
