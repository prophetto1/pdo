import { workbenchViewKey, type WorkbenchScope } from './workbench-view-state.ts'

export type SubmissionOrigin = Readonly<{
  organization_public_id: string; project_public_id: string; session_hash: string; chat_hash: string
}>
export type SubmissionCapability = {
  schema_version: 'pdo.message-submission-capability.v1'
  submission_schema: 'pdo.message-submission.v1'; receipt_schema: 'pdo.message-receipt.v1'
  submit_supported: boolean; status_supported: boolean; child_supported: false; attachments_supported: false
  scope_kind: 'main' | 'child' | 'unavailable'; delivery_mode: 'governed_main' | 'unavailable'
  msg_types: ('chat' | 'plan')[]; reason: string | null
}
export type OrdinaryMessageInput = {
  text: string; msgType?: 'chat' | 'plan'; replyTo?: number | null
  attachments?: readonly unknown[]; draftRevision: number
}
export type SubmissionRequest = Readonly<SubmissionOrigin & {
  type: 'message.submit'; schema_version: 'pdo.message-submission.v1'; submission_id: string
  text: string; channel: string; msg_type: 'chat' | 'plan'; reply_to: number | null; attachments: readonly []
}>
export type SubmissionReceipt = SubmissionOrigin & {
  type: 'message.submit.accepted'; schema_version: 'pdo.message-receipt.v1'; submission_id: string
  state: 'committed' | 'deleted'; source_message_id: number; source_message_uid: string
  deliveries: { agent_public_id: string; delivery_id: string }[]; committed_at: string
}
export type SubmissionEntry = Readonly<{
  scope: WorkbenchScope; request: SubmissionRequest; draftRevision: number; epoch: number
  state: 'pending' | 'confirmed' | 'failed' | 'unknown'; hadUncertainty: boolean
  receipt: SubmissionReceipt | null; error: { code: string; retryable: boolean } | null
  statusRequest: { requestId: string; epoch: number; retry: boolean } | null
}>
export type SubmissionContext = { scope: WorkbenchScope; epoch: number }

const record = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === 'object' && !Array.isArray(value)
export function canonicalSubmissionId(value: unknown): string | null {
  return typeof value === 'string' && /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i.test(value)
    ? value.toLowerCase() : null
}
export function submissionOrigin(scope: WorkbenchScope): SubmissionOrigin {
  return { organization_public_id: scope.organizationPublicId, project_public_id: scope.projectPublicId,
    session_hash: scope.sessionHash, chat_hash: scope.chatHash }
}
export function matchesSubmissionOrigin(value: unknown, scope: WorkbenchScope): boolean {
  return record(value) && Object.entries(submissionOrigin(scope)).every(([key, part]) => value[key] === part)
}
export function parseSubmissionCapability(value: unknown): SubmissionCapability | null {
  if (!record(value) || value.schema_version !== 'pdo.message-submission-capability.v1'
    || value.submission_schema !== 'pdo.message-submission.v1' || value.receipt_schema !== 'pdo.message-receipt.v1'
    || typeof value.submit_supported !== 'boolean' || typeof value.status_supported !== 'boolean'
    || value.child_supported !== false || value.attachments_supported !== false
    || !(value.scope_kind === 'main' || value.scope_kind === 'child' || value.scope_kind === 'unavailable')
    || !(value.delivery_mode === 'governed_main' || value.delivery_mode === 'unavailable')
    || !Array.isArray(value.msg_types) || value.msg_types.length !== 2
    || !value.msg_types.includes('chat') || !value.msg_types.includes('plan')
    || !(value.reason === null || typeof value.reason === 'string')) return null
  // A contradictory advertised child/unavailable capability grants no authority.
  if (value.scope_kind !== 'main' && (value.submit_supported || value.status_supported)) return null
  if (value.submit_supported && (value.delivery_mode !== 'governed_main' || value.reason !== null)) return null
  return { ...value, msg_types: [...value.msg_types] } as SubmissionCapability
}
export function ordinarySubmitAvailable(capability: SubmissionCapability | null): boolean {
  return capability?.scope_kind === 'main' && capability.submit_supported === true
}
export function isOneShotCommand(text: string): boolean {
  const first = text.replace(/@[\w-]+\s*/g, '').trim().toLowerCase().split(/\s+/)[0]
  return ['/clear', '/continue', '/hatmaking', '/artchallenge', '/roastreview', '/poetry'].includes(first)
}
export function createSubmissionRequest(scope: WorkbenchScope, id: string, input: OrdinaryMessageInput, channel = 'general'):
  { request: SubmissionRequest } | { code: string } {
  if (!workbenchViewKey(scope) || canonicalSubmissionId(id) !== id || !Number.isSafeInteger(input.draftRevision) || input.draftRevision < 0) return { code: 'message.invalid_request' }
  if (input.attachments?.length) return { code: 'message.attachments_not_supported' }
  const text = typeof input.text === 'string' ? input.text.trim() : ''
  const reply = input.replyTo ?? null
  if (!text || [...text].length > 65536 || !channel.trim() || [...channel.trim()].length > 80
    || (input.msgType !== undefined && !['chat', 'plan'].includes(input.msgType))
    || (reply !== null && (!Number.isInteger(reply) || reply < 0 || reply > 2147483647))) return { code: 'message.invalid_request' }
  if (isOneShotCommand(text)) return { code: 'message.command_not_retryable' }
  return { request: Object.freeze({ type: 'message.submit', schema_version: 'pdo.message-submission.v1',
    ...submissionOrigin(scope), submission_id: id, text, channel: channel.trim(), msg_type: input.msgType ?? 'chat',
    reply_to: reply, attachments: Object.freeze([]) as readonly [] }) }
}
export function parseSubmissionReceipt(value: unknown, scope: WorkbenchScope, id: string): SubmissionReceipt | null {
  if (!record(value) || value.type !== 'message.submit.accepted' || value.schema_version !== 'pdo.message-receipt.v1'
    || !matchesSubmissionOrigin(value, scope) || value.submission_id !== id
    || !(value.state === 'committed' || value.state === 'deleted')
    || !Number.isInteger(value.source_message_id) || (value.source_message_id as number) < 0 || (value.source_message_id as number) > 2147483647
    || typeof value.source_message_uid !== 'string' || canonicalSubmissionId(value.source_message_uid) !== value.source_message_uid
    || typeof value.committed_at !== 'string' || !Number.isFinite(Date.parse(value.committed_at))
    || !Array.isArray(value.deliveries)) return null
  const deliveries: SubmissionReceipt['deliveries'] = []
  for (const item of value.deliveries) {
    if (!record(item) || typeof item.agent_public_id !== 'string' || !item.agent_public_id.trim()
      || typeof item.delivery_id !== 'string' || canonicalSubmissionId(item.delivery_id) !== item.delivery_id) return null
    deliveries.push({ agent_public_id: item.agent_public_id, delivery_id: item.delivery_id as string })
  }
  if (new Set(deliveries.map(item => item.delivery_id)).size !== deliveries.length) return null
  return { ...submissionOrigin(scope), type: 'message.submit.accepted', schema_version: 'pdo.message-receipt.v1',
    submission_id: id, state: value.state as 'committed' | 'deleted', source_message_id: value.source_message_id as number,
    source_message_uid: value.source_message_uid as string, committed_at: value.committed_at, deliveries }
}
export function markSubmissionUnknown(entry: SubmissionEntry, code = 'message.receipt_unavailable'): SubmissionEntry {
  return entry.state === 'confirmed' || entry.state === 'failed' ? entry
    : { ...entry, state: 'unknown', hadUncertainty: true, error: { code, retryable: true } }
}
export function beginSubmissionStatus(entry: SubmissionEntry, epoch: number, requestId: string, retry: boolean): SubmissionEntry {
  return { ...entry, epoch, statusRequest: { requestId, epoch, retry } }
}
export function beginSubmissionRetry(entry: SubmissionEntry, epoch: number): SubmissionEntry {
  return { ...entry, epoch, state: 'pending', statusRequest: null, error: null }
}
export function reduceSubmissionFrame(entry: SubmissionEntry, payload: unknown, context: SubmissionContext): SubmissionEntry {
  if (workbenchViewKey(entry.scope) !== workbenchViewKey(context.scope) || entry.epoch !== context.epoch
    || !record(payload) || payload.schema_version !== 'pdo.message-receipt.v1'
    || !matchesSubmissionOrigin(payload, entry.scope) || payload.submission_id !== entry.request.submission_id) return entry
  const status = payload.type === 'message.submission.status' || payload.type === 'message.submission.status.error'
  if (status && (!entry.statusRequest || entry.statusRequest.epoch !== context.epoch
    || payload.request_id !== entry.statusRequest.requestId || canonicalSubmissionId(payload.request_id) !== payload.request_id)) return entry
  if (payload.type === 'message.submit.accepted' || payload.type === 'message.submission.status') {
    if (payload.type === 'message.submission.status' && payload.state === 'not_found') {
      if (payload.receipt !== null || entry.state === 'confirmed') return entry
      return { ...markSubmissionUnknown(entry, 'message.not_found'), statusRequest: null }
    }
    const receipt = parseSubmissionReceipt(status ? payload.receipt : payload, entry.scope, entry.request.submission_id)
    if (!receipt || (status && payload.state !== receipt.state)) return entry
    if (entry.receipt && (entry.receipt.source_message_uid !== receipt.source_message_uid
      || entry.receipt.source_message_id !== receipt.source_message_id
      || (entry.receipt.state === 'deleted' && receipt.state !== 'deleted'))) return entry
    return { ...entry, state: 'confirmed', receipt, error: null, statusRequest: null }
  }
  if (entry.state === 'confirmed' || !record(payload.error) || typeof payload.error.code !== 'string'
    || typeof payload.error.message !== 'string' || typeof payload.error.retryable !== 'boolean') return entry
  const error = { code: payload.error.code, retryable: payload.error.retryable }
  if (payload.type === 'message.submission.status.error') {
    if ('committed' in payload || 'receipt' in payload || 'state' in payload) return entry
    return { ...markSubmissionUnknown(entry), error, statusRequest: null }
  }
  if (payload.type === 'message.submit.unknown' && payload.committed === null) return { ...markSubmissionUnknown(entry), error }
  if (payload.type === 'message.submit.rejected' && payload.committed === false) return {
    ...entry, state: entry.hadUncertainty ? 'unknown' : 'failed', error,
  }
  return entry
}

export function submissionStatusLabel(entry: SubmissionEntry): string {
  if (entry.state === 'pending') return 'Sending…'
  if (entry.state === 'unknown') return 'Delivery unconfirmed. Check before retrying.'
  if (entry.state === 'failed') return 'Message was not sent.'
  if (entry.receipt?.state === 'deleted') return 'Sent and removed from the conversation.'
  return entry.receipt?.deliveries.length ? 'Sent · queued for agents' : 'Sent · saved to conversation'
}
