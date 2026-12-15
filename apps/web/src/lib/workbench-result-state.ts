import { z } from 'zod'
import type { WorkbenchScope, WorkbenchView } from './workbench-view-state.ts'

export const toolErrorMessages = {
  'tool.invalid_request': "The file inspection request is invalid.",
  'tool.operator_required': "The signed-in local runtime is required.",
  'tool.local_runtime_required': "The local runtime is required.",
  'tool.scope_not_found': "The requested conversation is unavailable.",
  'tool.actor_unavailable': "The selected agent runtime is unavailable.",
  'tool.resource_denied': "The selected resource is not permitted.",
  'tool.resource_stale': "The selected resource has changed.",
  'tool.request_conflict': "The request identity was already used for different input.",
  'tool.commit_unknown': "The request outcome is unknown; retain its identity for reconciliation.",
  'tool.owner_unavailable': "The tool owner is unavailable.",
  'tool.capacity_exceeded': "The file inspection capacity is full.",
  'tool.authorization_expired': "The file inspection authorization expired.",
  'tool.authorization_revoked': "The file inspection authorization is no longer valid.",
  'tool.execution_interrupted': "The file inspection was interrupted.",
  'tool.unavailable': "The selected runtime does not support this tool.",
  'tool.cancelled': "The file inspection was cancelled.",
  'tool.read_failed': "The file inspection could not be completed.",
  'tool.disabled': "File inspection is disabled.",
} as const

type ErrorCode = keyof typeof toolErrorMessages
const errorCode = (code: string): code is ErrorCode => Object.hasOwn(toolErrorMessages, code)
const retryable = new Set(['tool.commit_unknown', 'tool.owner_unavailable', 'tool.capacity_exceeded'])
const safeError = z.strictObject({ code: z.string().refine(errorCode), message: z.string(), retryable: z.boolean() })
  .refine(error => errorCode(error.code) && toolErrorMessages[error.code] === error.message && error.retryable === retryable.has(error.code))
const uuid = z.string().length(36).regex(/^[a-f\d]{8}-[a-f\d]{4}-[a-f\d]{4}-[a-f\d]{4}-[a-f\d]{12}$/i).transform(s => s.toLowerCase())
const publicId = (limit: number) => z.string().min(1).max(limit).regex(/^[a-zA-Z0-9][a-zA-Z0-9_-]*(?![\s\S])/)
const revision = z.string().length(64).regex(/^[a-f\d]{64}$/)
const path = z.string().min(1).max(1024).refine(s => s === s.trim() && !/[\u0000-\u001f\\:%]/.test(s)
  && s.split('/').every(p => p !== '' && p !== '.' && p !== '..'))
const timestamp = z.string().regex(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z(?![\s\S])/)
  .refine(s => !s.startsWith('0000') && Number.isFinite(Date.parse(s)) && new Date(s).toISOString().slice(0, 19) === s.slice(0, 19))
const origin = { organization_public_id: publicId(160), project_public_id: publicId(160),
  session_hash: publicId(80), chat_hash: publicId(80) }
const identity = { ...origin, source_message_id: z.int().min(0).max(2_147_483_647), source_message_uid: uuid,
  agent_public_id: publicId(80), runtime_session_id: z.string().length(35).regex(/^rt_[a-f\d]{32}$/),
  delivery_id: uuid, run_id: z.string(), tool_call_id: uuid }
const file = { kind: z.literal('file_ref'), repository_public_id: publicId(160), repository_attachment_public_id: publicId(160), path }
const requestedFile = z.strictObject({ ...file, expected_revision: revision })
const fileReference = z.strictObject({ ...file, revision, size: z.int().min(0).max(524_288) })
const requestSchema = z.strictObject({ type: z.literal('tool.inspect_file.request'), request_id: uuid,
  recipient_agent_public_id: publicId(80), channel: publicId(80), resource: requestedFile })
const toolName = z.literal('workspace_read_file')
const terminalFailures = new Set(['tool.authorization_expired','tool.authorization_revoked','tool.execution_interrupted','tool.unavailable','tool.read_failed'])
const version = z.literal('pdo.tool-result-event.v1')
const capability = z.strictObject({ schema_version: z.literal('pdo.file-tool-capability.v1'),
  request_supported: z.boolean(), lookup_supported: z.boolean(), snapshot_supported: z.boolean(), cancel_supported: z.boolean(),
  event_schema: version, scope_kind: z.enum(['main','child','unavailable']), child_supported: z.literal(false),
  tool_name: toolName, reason: z.string().refine(errorCode).nullable(), max_snapshot_limit: z.literal(50) })
  .refine(c => c.scope_kind === 'main' || !(c.request_supported || c.lookup_supported || c.snapshot_supported || c.cancel_supported))

const matchingRun = (v: { delivery_id: string; run_id: string }) => v.run_id === 'delivery:' + v.delivery_id
const accepted = z.strictObject({ type: z.literal('tool.inspect_file.accepted'), ...identity, request_id: uuid, status: z.literal('queued') }).refine(matchingRun)
const rejected = z.strictObject({ type: z.literal('tool.inspect_file.rejected'), ...origin, request_id: uuid.nullable(), error: safeError })
  .refine(r => r.error.code !== 'tool.commit_unknown' && (r.request_id !== null || r.error.code === 'tool.invalid_request'))
const unknown = z.strictObject({ type: z.literal('tool.inspect_file.unknown'), ...origin, request_id: uuid, error: safeError })
  .refine(r => r.error.code === 'tool.commit_unknown')
const receipt = z.discriminatedUnion('type', [accepted, rejected, unknown])
const event = z.strictObject({ schema_version: version, ...identity, event_id: uuid, inspection_request_id: uuid,
  sequence: z.int().min(1).max(4), tool_name: toolName,
  status: z.enum(['queued','starting','running','completed','failed','cancelled']), occurred_at: timestamp,
  resource: fileReference.nullable(), error: safeError.nullable() }).refine(matchingRun).refine(e => {
    if (e.status === 'completed') return e.sequence === 4 && e.resource !== null && e.error === null
    if (e.resource !== null) return false
    if (e.status === 'cancelled') return e.sequence >= 2 && e.error?.code === 'tool.cancelled'
    if (e.status === 'failed') return e.sequence >= 2 && e.error !== null && terminalFailures.has(e.error.code)
    return e.error === null && e.sequence === { queued: 1, starting: 2, running: 3 }[e.status]
  })

const eventFrame = z.strictObject({ type: z.literal('tool.event'), data: event })
const cursor = z.string().min(1).max(2048).regex(/^[A-Za-z0-9_.-]+(?![\s\S])/)
const snapshot = z.strictObject({ type: z.literal('tool.snapshot'), ...origin, request_id: uuid, complete: z.boolean(),
  next_cursor: cursor.nullable(), events: z.array(event).max(50) }).refine(s => s.complete === (s.next_cursor === null))
const snapshotRejected = z.strictObject({ type: z.literal('tool.snapshot.rejected'), ...origin, request_id: uuid.nullable(), error: safeError })
  .refine(r => r.request_id !== null || r.error.code === 'tool.invalid_request')
const serverFrames = z.discriminatedUnion('type', [eventFrame, snapshot, snapshotRejected])

type Origin = Omit<WorkbenchScope,'userId'>
type WireOrigin = { organization_public_id: string; project_public_id: string; session_hash: string; chat_hash: string }
const normalizeOrigin = (w: WireOrigin): Origin => ({ organizationPublicId: w.organization_public_id,
  projectPublicId: w.project_public_id, sessionHash: w.session_hash, chatHash: w.chat_hash })
export function sameResultOrigin(a: Origin, b: Origin) {
  return a.organizationPublicId === b.organizationPublicId && a.projectPublicId === b.projectPublicId
    && a.sessionHash === b.sessionHash && a.chatHash === b.chatHash
}
function normalizeEvent(w: z.infer<typeof event>) {
  return { ...normalizeOrigin(w), schemaVersion: w.schema_version, eventId: w.event_id,
    inspectionRequestId: w.inspection_request_id, sequence: w.sequence, sourceMessageSequence: w.source_message_id,
    sourceMessageUid: w.source_message_uid, agentPublicId: w.agent_public_id, runtimeSessionId: w.runtime_session_id,
    deliveryId: w.delivery_id, runId: w.run_id, toolCallId: w.tool_call_id, toolName: w.tool_name, status: w.status, occurredAt: w.occurred_at,
    resource: w.resource && { kind: w.resource.kind, repositoryPublicId: w.resource.repository_public_id,
      repositoryAttachmentPublicId: w.resource.repository_attachment_public_id, path: w.resource.path, revision: w.resource.revision, size: w.resource.size },
    error: w.error }
}
export type WorkbenchResultEvent = ReturnType<typeof normalizeEvent>
export type FileReference = NonNullable<WorkbenchResultEvent['resource']>
export type InspectionRequest = z.infer<typeof requestSchema>
export type InspectionCapability = z.infer<typeof capability>
export type FileInspectionReceipt = z.infer<typeof receipt>
export type RequestInput = Pick<InspectionRequest,'recipient_agent_public_id'|'resource'>
export function makeInspectionRequest(input: RequestInput, channel: string, id: string): InspectionRequest | null {
  return requestSchema.safeParse({ type: 'tool.inspect_file.request', request_id: id, channel, ...input }).data ?? null
}
export function parseInspectionCapability(value: unknown) {
  return capability.safeParse(value).data ?? null
}
export function parseWorkbenchResultEvent(value: unknown): WorkbenchResultEvent | null {
  const wire = event.safeParse(value)
  return wire.success ? normalizeEvent(wire.data) : null
}
export function parseFileInspectionReceipt(value: unknown, scope: WorkbenchScope, pendingRequestId: string | null) {
  const r = receipt.safeParse(value).data
  return r && r.request_id === pendingRequestId && sameResultOrigin(normalizeOrigin(r), scope) ? r : null
}
export function workbenchResultKey(e: Origin & Pick<WorkbenchResultEvent, 'deliveryId' | 'toolCallId'>) {
  return JSON.stringify([e.organizationPublicId, e.projectPublicId, e.sessionHash, e.chatHash, e.deliveryId, e.toolCallId])
}
export function matchesResultSource(e: WorkbenchResultEvent, message: {id?: number | string; uid?: string; type?: string; sender?: string}, scope: WorkbenchScope) {
  return sameResultOrigin(e, scope) && message.type === 'message' && message.sender === 'user'
    && e.sourceMessageSequence === message.id && e.sourceMessageUid === message.uid
}
export function parseWorkbenchToolFrame(value: unknown, ctx: {scopeReady: boolean; scope: WorkbenchScope; snapshotRequestId: string | null}) {
  if (!ctx.scopeReady) return null
  const f = serverFrames.safeParse(value).data
  if (!f) return null
  if (f.type === 'tool.event') {
    const e = normalizeEvent(f.data)
    return sameResultOrigin(e, ctx.scope) ? { events: [e], replay: false, nextCursor: null, error: null } : null
  }
  if (!sameResultOrigin(normalizeOrigin(f), ctx.scope) || !ctx.snapshotRequestId || f.request_id !== ctx.snapshotRequestId) return null
  if (f.type === 'tool.snapshot.rejected') return { events: [], replay: true, nextCursor: null, error: f.error }
  const events = f.events.map(normalizeEvent)
  if (events.some(e => !sameResultOrigin(e, ctx.scope)) || new Set(events.map(workbenchResultKey)).size !== events.length) return null
  return { events, replay: true, nextCursor: f.next_cursor, error: null }
}

export const terminalResult = (status: WorkbenchResultEvent['status']) => ['completed','failed','cancelled'].includes(status)
export type ResultEntry = { event: WorkbenchResultEvent; seen: WorkbenchResultEvent[]; replay: boolean; conflict: boolean }
export type ResultList = Record<string,ResultEntry>
function sameIdentity(a: WorkbenchResultEvent, b: WorkbenchResultEvent) {
  return a.inspectionRequestId === b.inspectionRequestId && a.sourceMessageSequence === b.sourceMessageSequence
    && a.sourceMessageUid === b.sourceMessageUid && a.agentPublicId === b.agentPublicId && a.runtimeSessionId === b.runtimeSessionId
}
export function mergeWorkbenchResult(results: ResultList, incoming: WorkbenchResultEvent, replay: boolean): ResultList {
  const key = workbenchResultKey(incoming)
  const current = results[key]
  if (current?.conflict) return results
  const collision = Object.entries(results).find(([k, entry]) => k !== key && entry.seen.some(e => e.eventId === incoming.eventId))
  if (collision) return { ...results, [collision[0]]: { ...collision[1], conflict: true },
    [key]: { event: current?.event ?? incoming, seen: current?.seen ?? [incoming], replay, conflict: true } }
  if (!current) return { ...results, [key]: { event: incoming, seen: [incoming], replay, conflict: false } }
  const previous = current.seen.find(e => e.sequence === incoming.sequence || e.eventId === incoming.eventId)
  if (!sameIdentity(current.event, incoming) || (previous && JSON.stringify(previous) !== JSON.stringify(incoming))) {
    return { ...results, [key]: { ...current, conflict: true } }
  }
  if (previous) return results
  if (incoming.sequence < current.event.sequence) {
    if (terminalResult(incoming.status)) return { ...results, [key]: { ...current, conflict: true } }
    return { ...results, [key]: { ...current, seen: [...current.seen, incoming] } }
  }
  if (terminalResult(current.event.status)) return { ...results, [key]: { ...current, conflict: true } }
  return { ...results, [key]: { event: incoming, seen: [...current.seen, incoming], replay, conflict: false } }
}
export function reduceResultAttention(view: WorkbenchView, event: WorkbenchResultEvent, context: {
  scope: WorkbenchScope; dirty: boolean; visible: boolean; replay: boolean; acceptedSequence: number
}): WorkbenchView {
  if (!sameResultOrigin(event, context.scope) || event.sequence <= context.acceptedSequence || context.replay || event.status !== 'completed') return view
  const key = workbenchResultKey(event)
  if (view.selectedResultKey === key) return view
  const blocked = context.dirty || !context.visible || view.mode === 'computer' || !!view.pinnedResultKey || view.followRunId !== event.runId
  if (blocked) return view.pendingResultKeys.includes(key) ? view : { ...view, pendingResultKeys: [...view.pendingResultKeys, key] }
  return { ...view, destination: 'activity', selectedResultKey: key, pendingResultKeys: view.pendingResultKeys.filter(k => k !== key) }
}
export type LocalInspection = {
  request: InspectionRequest
  state: 'pending' | 'unknown' | 'accepted' | 'rejected' | 'conflict'
  uncertain: boolean
  message?: string
  receipt?: z.infer<typeof accepted>
  cancellation?: { id: string; phase: 'pending' | 'unknown' | 'denied'; message: string }
}

function inspectionConflict(entry: LocalInspection): LocalInspection {
  return entry.state === 'conflict' ? entry : {
    ...entry, state: 'conflict', uncertain: true, message: 'The inspection receipt and result history disagree.',
  }
}

export function applyInspectionReceipt(entry: LocalInspection, incoming: FileInspectionReceipt): LocalInspection {
  if (incoming.request_id !== entry.request.request_id || entry.state === 'conflict') return entry
  if (incoming.type === 'tool.inspect_file.accepted') {
    if (entry.receipt) {
      // Strict parsing gives each immutable receipt the same field order and normalized UUIDs.
      return JSON.stringify(entry.receipt) === JSON.stringify(incoming) ? entry : inspectionConflict(entry)
    }
    const next = { ...entry, receipt: incoming }
    if (incoming.agent_public_id !== entry.request.recipient_agent_public_id) return inspectionConflict(next)
    return { ...next, state: 'accepted', uncertain: false, message: undefined }
  }
  if (entry.receipt) return entry
  const uncertain = entry.uncertain || incoming.type === 'tool.inspect_file.unknown'
  return { ...entry, state: uncertain ? 'unknown' : 'rejected', uncertain, message: incoming.error.message }
}

export function reconcileInspection(entry: LocalInspection, event: WorkbenchResultEvent): LocalInspection {
  const issued = entry.receipt
  // Request IDs can be shared by different issuers. Bind an event only by the sender's accepted call.
  if (!issued || issued.delivery_id !== event.deliveryId || issued.tool_call_id !== event.toolCallId) return entry
  const file = entry.request.resource
  if (!sameResultOrigin(normalizeOrigin(issued), event) || issued.run_id !== event.runId
    || issued.request_id !== event.inspectionRequestId || issued.agent_public_id !== event.agentPublicId
    || issued.runtime_session_id !== event.runtimeSessionId || issued.source_message_id !== event.sourceMessageSequence
    || issued.source_message_uid !== event.sourceMessageUid) return inspectionConflict(entry)
  if (event.resource && (event.resource.repositoryPublicId !== file.repository_public_id
    || event.resource.repositoryAttachmentPublicId !== file.repository_attachment_public_id
    || event.resource.path !== file.path || event.resource.revision !== file.expected_revision)) return inspectionConflict(entry)
  return entry.cancellation && terminalResult(event.status) ? { ...entry, cancellation: undefined } : entry
}

/** Join sender-only receipts to authoritative room results in either arrival order. */
export function reconcileInspectionResults(initialRequests: Record<string, LocalInspection>, initialResults: ResultList) {
  let requests = initialRequests
  let results = initialResults
  for (const entry of Object.values(requests)) {
    const issued = entry.receipt
    if (!issued) continue
    const key = workbenchResultKey({ ...normalizeOrigin(issued), deliveryId: issued.delivery_id, toolCallId: issued.tool_call_id })
    const result = results[key]
    if (!result) continue
    const next = result.conflict ? inspectionConflict(entry) : reconcileInspection(entry, result.event)
    if (next !== entry) requests = { ...requests, [entry.request.request_id]: next }
    if (next.state === 'conflict' && !result.conflict) results = { ...results, [key]: { ...result, conflict: true } }
  }
  return { requests, results }
}

export function fileMatchesReference(ref: FileReference, file: {repository_public_id: string; repository_attachment_public_id: string; path: string; revision: string; size: number}) {
  return file.repository_public_id === ref.repositoryPublicId && file.repository_attachment_public_id === ref.repositoryAttachmentPublicId
    && file.path === ref.path && file.revision === ref.revision && file.size === ref.size
}

/** Bound retained display history while keeping the selected, pinned and in-flight calls. The server owns replay. */
export function retainResultWindow(results: ResultList, protectedKeys: (string | null)[], limit = 500): ResultList {
  const entries = Object.entries(results)
  if (entries.length <= limit) return results
  const retained = { ...results }
  let remaining = entries.length - limit
  for (const [key, item] of entries) {
    if (remaining === 0) break
    if (protectedKeys.includes(key) || !terminalResult(item.event.status)) continue
    delete retained[key]
    remaining--
  }
  return retained
}
