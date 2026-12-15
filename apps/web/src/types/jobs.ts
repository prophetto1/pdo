export type JobStatus = 'todo' | 'active' | 'closed'

export type JobRecord = {
  id: number
  uid?: string
  type: string
  title: string
  body?: string
  status: JobStatus
  archived: boolean
  version: number
  channel?: string
  created_by?: string
  assignee?: string
  anchor_msg_id?: number | null
  sort_order?: number
  created_at?: number
  updated_at?: number
  messages?: JobMessage[]
}

export type JobMessage = {
  id: number
  message_index?: number
  uid?: string
  sender: string
  text: string
  time?: string
  timestamp?: number
  type?: string
  msg_type?: string
  attachments?: unknown[]
  deleted?: boolean
  resolved?: string | null
  job_id?: number
}

export type CreateJobInput = {
  assignee?: string
  body?: string
  channel?: string
  title: string
  type?: string
}

export type UpdateJobInput = {
  archived?: boolean
  assignee?: string
  status?: JobStatus
  title?: string
  version?: number
}

export type CreateJobMessageInput = {
  attachments?: unknown[]
  sender?: string
  text: string
  type?: string
}
