import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'

import { pdoApiUrl } from '@/lib/pdo-api'
import {
  parseRoomLiveAgents,
  roomAgentStatusQueryKey,
  roomInvocationOptionsQueryKey,
  type RoomAgentStatusResponse,
} from '@/lib/room-agents-api'
import { QUERY_KEYS, type ProjectWorkspaceWatchCursor } from '@/lib/query-policy'
import { scopeQueryString, type ClientSessionScope } from '@/lib/session-scope'
import { workbenchViewKey, type WorkbenchScope } from '@/lib/workbench-view-state'
import { applyInspectionReceipt, makeInspectionRequest, mergeWorkbenchResult, parseFileInspectionReceipt,
  parseInspectionCapability, parseWorkbenchToolFrame, reconcileInspectionResults, retainResultWindow, terminalResult,
  type InspectionCapability, type LocalInspection, type RequestInput, type ResultList } from '@/lib/workbench-result-state'
import { beginSubmissionRetry, beginSubmissionStatus, isOneShotCommand, markSubmissionUnknown,
  ordinarySubmitAvailable, parseSubmissionCapability, reduceSubmissionFrame,
  submissionOrigin, type OrdinaryMessageInput, type SubmissionCapability, type SubmissionEntry } from '@/lib/chat-submission-state'
import { clearDraftIfRevision } from '@/stores/chat-draft-store'
import { getWorkbenchView, updateWorkbenchView } from '@/stores/workbench-view-store'
import { getSubmission, registerSubmissionReset, reserveOrdinarySubmission, updateSubmission, useChatSubmissionStore } from '@/stores/chat-submission-store'
import { readParticipants, type GroupChat } from '@/lib/group-chat'

export type PdoRoomMessage = {
  author?: { kind: 'person' | 'agent'; key?: string }
  queued_agent_ids?: string[]
  reply_to?: number
  id?: number | string
  uid?: string
  sender: string
  text: string
  type?: string
  timestamp?: number
  time?: string
  channel?: string
  attachments?: unknown[]
  metadata?: Record<string, unknown>
}

export type PdoSchedule = {
  id: string
  prompt: string
  targets: string[]
  channel: string
  interval_seconds: number
  daily_at?: string | null
  next_run?: number
  created_at?: number
  last_run?: number | null
  active?: boolean
  one_shot?: boolean
  created_by?: string
}

export type PdoConnectionState = 'closed' | 'connecting' | 'open'

export type PdoCloseReason =
  | {
      code: 4003
      kind: 'auth_rejected'
      reason: string
    }
  | {
      code: 4004
      kind: 'scope_not_found'
      reason: string
    }
  | {
      code: number
      kind: 'transport_closed'
      reason: string
    }

type SendPdoMessageInput = {
  text: string
  attachments?: unknown[]
  /** Product message kind stored as msg_type (chat, plan, …). */
  msgType?: string
  metadata?: Record<string, unknown>
}

type UsePdoRoomOptions = {
  accountId?: string
  chatHash?: string
  channel?: string
  organizationPublicId?: string
  projectPublicId?: string
  repositoryAttachmentPublicId?: string
  repositoryPublicId?: string
  sessionHash?: string
  workspaceEventCarrier?: boolean
}

export type LegacyActionLifetime = Readonly<{ scope: WorkbenchScope; epoch: number; token: symbol }>
export type OrdinarySubmissionResult = { submissionId: string; state: SubmissionEntry['state']; created: boolean }
  | { state: 'unavailable' | 'invalid'; code: string }
type LiveSubmissionConnection = { socket: WebSocket; scope: WorkbenchScope; epoch: number;
  capability: SubmissionCapability | null; inspection: InspectionCapability | null; snapshot: () => void;
  lifetime: LegacyActionLifetime; current: () => boolean }

type Inspections = { ownerKey: string | null; capability: InspectionCapability | null; results: ResultList;
  requests: Record<string, LocalInspection>; notice: string | null }
const emptyInspections = (ownerKey: string | null): Inspections => ({ ownerKey, capability: null, results: {}, requests: {}, notice: null })

const MAX_RENDERED_MESSAGES = 500
const AUTH_REJECTED_CLOSE_CODE = 4003
const SCOPE_NOT_FOUND_CLOSE_CODE = 4004

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function messageKey(message: PdoRoomMessage) {
  if (message.type === 'message' && typeof message.id === 'number' && message.uid) return JSON.stringify([message.id, message.uid])
  if (message.uid) {
    return `uid:${message.uid}`
  }

  if (message.id !== undefined) {
    return `id:${message.id}`
  }

  return [
    message.channel ?? 'general',
    message.sender,
    message.timestamp ?? '',
    message.text,
  ].join(':')
}

function normalizeMessage(value: unknown): PdoRoomMessage | null {
  if (!isObject(value)) {
    return null
  }

  const rawText = value.text
  const text = typeof rawText === 'string' ? rawText : ''
  const rawAttachments = value.attachments
  const attachments = Array.isArray(rawAttachments) ? rawAttachments : []

  // Allow attachment-only or plan metadata messages (text may be empty).
  if (!text.trim() && attachments.length === 0) {
    const meta = isObject(value.metadata) ? value.metadata : undefined
    const type = typeof value.type === 'string' ? value.type : ''
    const looksPlan =
      type === 'plan' ||
      type === 'plan_card' ||
      (meta &&
        (meta.card === 'plan' ||
          meta.kind === 'plan' ||
          meta.is_plan === true ||
          (isObject(meta.plan) && true)))
    if (!looksPlan) {
      return null
    }
  }

  const rawSender = value.sender
  const sender = typeof rawSender === 'string' && rawSender.trim() ? rawSender : 'system'
  const rawChannel = value.channel
  const channel = typeof rawChannel === 'string' && rawChannel.trim() ? rawChannel : 'general'
  const author = isObject(value.author) ? value.author : null

  return {
    attachments,
    author: author && (author.kind === 'person' || author.kind === 'agent')
      ? { kind: author.kind, key: typeof author.key === 'string' ? author.key : undefined } : undefined,
    queued_agent_ids: Array.isArray(value.queued_agent_ids)
      ? value.queued_agent_ids.filter((id): id is string => typeof id === 'string') : undefined,
    reply_to: typeof value.reply_to === 'number' ? value.reply_to : undefined,
    channel,
    id: typeof value.id === 'number' || typeof value.id === 'string' ? value.id : undefined,
    metadata: isObject(value.metadata) ? value.metadata : undefined,
    sender,
    text,
    time: typeof value.time === 'string' ? value.time : undefined,
    timestamp: typeof value.timestamp === 'number' ? value.timestamp : undefined,
    type: typeof value.type === 'string' ? value.type : undefined,
    uid: typeof value.uid === 'string' ? value.uid : undefined,
  }
}

function normalizeSchedule(value: unknown): PdoSchedule | null {
  if (!isObject(value) || typeof value.id !== 'string') {
    return null
  }

  const rawTargets = value.targets
  const targets = Array.isArray(rawTargets)
    ? rawTargets.filter((target): target is string => typeof target === 'string')
    : []

  return {
    active: typeof value.active === 'boolean' ? value.active : true,
    channel: typeof value.channel === 'string' && value.channel.trim() ? value.channel : 'general',
    created_at: typeof value.created_at === 'number' ? value.created_at : undefined,
    created_by: typeof value.created_by === 'string' ? value.created_by : undefined,
    daily_at: typeof value.daily_at === 'string' ? value.daily_at : null,
    id: value.id,
    interval_seconds: typeof value.interval_seconds === 'number' ? value.interval_seconds : 0,
    last_run: typeof value.last_run === 'number' ? value.last_run : null,
    next_run: typeof value.next_run === 'number' ? value.next_run : undefined,
    one_shot: typeof value.one_shot === 'boolean' ? value.one_shot : false,
    prompt: typeof value.prompt === 'string' ? value.prompt : '',
    targets,
  }
}

function mergeMessages(
  currentMessages: PdoRoomMessage[],
  incomingMessages: PdoRoomMessage[]
) {
  const byKey = new Map<string, PdoRoomMessage>()

  for (const message of currentMessages) {
    byKey.set(messageKey(message), message)
  }

  for (const message of incomingMessages) {
    byKey.set(messageKey(message), message)
  }

  return Array.from(byKey.values())
    .sort((a, b) => {
      const aTimestamp = a.timestamp ?? 0
      const bTimestamp = b.timestamp ?? 0

      if (aTimestamp !== bTimestamp) {
        return aTimestamp - bTimestamp
      }

      return String(a.id ?? '').localeCompare(String(b.id ?? ''))
    })
    .slice(-MAX_RENDERED_MESSAGES)
}

function websocketUrl(
  scope: ClientSessionScope,
  chatHash?: string,
  workspaceEventCarrier = false,
) {
  if (typeof window === 'undefined') {
    throw new Error('WebSocket URL resolution requires a browser origin.')
  }
  const params = new URLSearchParams(scopeQueryString(scope))
  if (chatHash) params.set('chat_hash', chatHash)
  if (workspaceEventCarrier) params.set('workspace_events', '1')
  const url = new URL(pdoApiUrl(`/ws?${params.toString()}`), window.location.origin)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}

export function usePdoRoom({
  accountId,
  chatHash,
  channel = 'general',
  organizationPublicId,
  projectPublicId,
  repositoryAttachmentPublicId,
  repositoryPublicId,
  sessionHash,
  workspaceEventCarrier = false,
}: UsePdoRoomOptions = {}) {
  const queryClient = useQueryClient()
  const [connectionState, setConnectionState] = useState<PdoConnectionState>('connecting')
  const [closeReason, setCloseReason] = useState<PdoCloseReason | null>(null)
  const [messages, setMessages] = useState<PdoRoomMessage[]>([])
  const [schedules, setSchedules] = useState<PdoSchedule[]>([])
  const [connectionAttempt, setConnectionAttempt] = useState(0)
  const authRefreshAttemptedRef = useRef(false)
  const pendingMessagesRef = useRef<SendPdoMessageInput[]>([])
  const scopeReadyRef = useRef(false)
  const socketRef = useRef<WebSocket | null>(null)
  const workspaceEventCarrierRef = useRef(workspaceEventCarrier)
  const repositoryCursorRef = useRef<ProjectWorkspaceWatchCursor | null>(null)
  const generationRef = useRef(0)
  const liveSubmissionRef = useRef<LiveSubmissionConnection | null>(null)
  const submissionTimersRef = useRef(new Map<string, ReturnType<typeof setTimeout>>())
  const [submissionCapability, setSubmissionCapability] = useState<SubmissionCapability | null>(null)
  const [groupChat, setGroupChat] = useState<GroupChat | null>(null)
  const ownerScope = accountId && organizationPublicId && projectPublicId && sessionHash && chatHash
    ? { userId: accountId, organizationPublicId, projectPublicId, sessionHash, chatHash } : null
  const ownerKey = ownerScope ? workbenchViewKey(ownerScope) : null
  const ownerKeyRef = useRef(ownerKey)
  ownerKeyRef.current = ownerKey
  const [inspections, setInspections] = useState(() => emptyInspections(ownerKey))
  const inspectionsRef = useRef(inspections)
  // Disabled may mean a transient owner/schema outage. Retain only the sender's uncertain
  // input privately for this authenticated origin, until a fresh positive visibility grant.
  const suspendedInspections = useRef<{ ownerKey: string | null; requests: Record<string, LocalInspection> }>({ ownerKey, requests: {} })
  if (suspendedInspections.current.ownerKey !== ownerKey) suspendedInspections.current = { ownerKey, requests: {} }
  const inspectionTimers = useRef(new Map<string, ReturnType<typeof setTimeout>>())
  const updateInspections = useCallback((key: string | null, change: (state: Inspections) => Inspections) => {
    if (key !== ownerKeyRef.current) return
    const current = inspectionsRef.current.ownerKey === key ? inspectionsRef.current : emptyInspections(key)
    const next = change(current)
    if (current === next && current === inspectionsRef.current) return
    inspectionsRef.current = next
    setInspections(next)
  }, [])
  const clearInspectionTimer = useCallback((id: string) => {
    clearTimeout(inspectionTimers.current.get(id))
    inspectionTimers.current.delete(id)
  }, [])
  const disconnectInspections = useCallback((key: string | null, clearRequests = false) => {
    if (clearRequests && suspendedInspections.current.ownerKey === key) suspendedInspections.current = { ownerKey: key, requests: {} }
    for (const id of inspectionTimers.current.keys()) clearInspectionTimer(id)
    updateInspections(key, old => ({ ...emptyInspections(key), requests: clearRequests ? {} : Object.fromEntries(
      Object.entries(old.requests).map(([id, entry]) => {
        const next = entry.state === 'pending' ? { ...entry, state: 'unknown' as const, uncertain: true } : entry
        return [id, next.cancellation?.phase === 'pending' ? { ...next, cancellation: { ...next.cancellation,
          phase: 'unknown', message: 'Cancellation outcome unknown.' } } : next]
      })) }))
  }, [clearInspectionTimer, updateInspections])
  const pendingEntries = useChatSubmissionStore(state => state.entries)
  const submissionStates = useMemo(() => Object.values(pendingEntries)
    .filter(entry => workbenchViewKey(entry.scope) === ownerKey), [pendingEntries, ownerKey])
  useEffect(() => {
    workspaceEventCarrierRef.current = workspaceEventCarrier
  }, [workspaceEventCarrier])

  const scope =
    organizationPublicId && projectPublicId && sessionHash
      ? { organizationPublicId, projectPublicId, sessionHash }
      : undefined

  const reconnect = useCallback(() => {
    setConnectionAttempt((current) => current + 1)
  }, [])

  const clearSubmissionTimer = useCallback((id: string) => {
    const timer = submissionTimersRef.current.get(id)
    if (timer !== undefined) clearTimeout(timer)
    submissionTimersRef.current.delete(id)
  }, [])
  const liveSubmission = useCallback(() => {
    const live = liveSubmissionRef.current
    return live && live.current() && live.socket.readyState === WebSocket.OPEN && scopeReadyRef.current
      && workbenchViewKey(live.scope) === ownerKeyRef.current ? live : null
  }, [])
  const sendInspection = useCallback((entry: LocalInspection) => {
    const live = liveSubmission()
    if (!live) return false
    const key = workbenchViewKey(live.scope)
    const id = entry.request.request_id
    updateInspections(key, s => ({ ...s, requests: { ...s.requests, [id]: entry } }))
    const markUnknown = () => {
      clearInspectionTimer(id)
      updateInspections(key, s => s.requests[id]?.state === 'pending' ? { ...s, requests: { ...s.requests,
        [id]: { ...s.requests[id], state: 'unknown', uncertain: true } } } : s)
    }
    clearInspectionTimer(id)
    try {
      live.socket.send(JSON.stringify(entry.request))
      inspectionTimers.current.set(id, setTimeout(markUnknown, 5000))
    } catch { markUnknown() }
    return true
  }, [clearInspectionTimer, liveSubmission, updateInspections])
  const requestFileInspection = useCallback((input: RequestInput) => {
    const live = liveSubmission()
    if (!live?.inspection?.snapshot_supported || !live.inspection.request_supported) return null
    const state = inspectionsRef.current
    if (state.ownerKey !== workbenchViewKey(live.scope)) return null
    const request = makeInspectionRequest(input, channel, crypto.randomUUID())
    if (!request) return null
    const existing = Object.values(state.requests).find(entry =>
      (entry.state === 'pending' || entry.state === 'unknown' || entry.state === 'conflict' || (entry.state === 'accepted'
        && !Object.values(state.results).some(r => r.event.deliveryId === entry.receipt?.delivery_id && r.event.toolCallId === entry.receipt?.tool_call_id && terminalResult(r.event.status))))
      && entry.request.recipient_agent_public_id === request.recipient_agent_public_id
      && JSON.stringify(entry.request.resource) === JSON.stringify(request.resource))
    if (existing) return existing.request.request_id
    return sendInspection({ request, state: 'pending', uncertain: false }) ? request.request_id : null
  }, [channel, liveSubmission, sendInspection])
  const retryFileInspection = useCallback((id: string) => {
    const live = liveSubmission()
    const entry = inspectionsRef.current.requests[id]
    if (!live?.inspection?.lookup_supported || !entry || entry.state !== 'unknown') return false
    return sendInspection({ ...entry, state: 'pending', uncertain: true })
  }, [liveSubmission, sendInspection])
  const checkFileInspections = useCallback(() => liveSubmission()?.snapshot(), [liveSubmission])
  const cancelFileInspection = useCallback((id: string) => {
    const live = liveSubmission()
    const entry = inspectionsRef.current.requests[id]
    if (!live?.inspection?.cancel_supported || entry?.state !== 'accepted' || !entry.receipt || entry.cancellation?.phase === 'pending') return false
    const result = Object.values(inspectionsRef.current.results).find(r => r.event.deliveryId === entry.receipt?.delivery_id && r.event.toolCallId === entry.receipt?.tool_call_id)
    if (result && (result.conflict || terminalResult(result.event.status))) return false
    const key = workbenchViewKey(live.scope)
    const cancelId = crypto.randomUUID()
    const markUnknown = () => {
      clearInspectionTimer(cancelId)
      updateInspections(key, s => s.requests[id]?.cancellation?.id === cancelId && s.requests[id].cancellation?.phase === 'pending'
        ? { ...s, requests: { ...s.requests, [id]: { ...s.requests[id], cancellation: {
          id: cancelId, phase: 'unknown', message: 'Cancellation outcome unknown.',
        } } } } : s)
    }
    updateInspections(key, s => ({ ...s, requests: { ...s.requests, [id]: { ...entry, cancellation: {
      id: cancelId, phase: 'pending', message: 'Cancellation requested.',
    } } } }))
    try {
      live.socket.send(JSON.stringify({ type: 'tool.inspect_file.cancel', request_id: cancelId,
        delivery_id: entry.receipt.delivery_id, tool_call_id: entry.receipt.tool_call_id }))
      inspectionTimers.current.set(cancelId, setTimeout(markUnknown, 5000))
    } catch { markUnknown() }
    return true
  }, [clearInspectionTimer, liveSubmission, updateInspections])
  const awaitSubmission = useCallback((live: LiveSubmissionConnection, id: string) => {
    clearSubmissionTimer(id)
    submissionTimersRef.current.set(id, setTimeout(() => {
      submissionTimersRef.current.delete(id)
      if (!live.current()) return
      updateSubmission(live.scope, id, entry => entry.epoch === live.epoch
        ? markSubmissionUnknown(entry) : entry)
    }, 5000))
  }, [clearSubmissionTimer])
  const sendFrozenSubmission = useCallback((entry: SubmissionEntry) => {
    const live = liveSubmission()
    if (!live || !ordinarySubmitAvailable(live.capability)
      || workbenchViewKey(entry.scope) !== workbenchViewKey(live.scope)) return false
    const id = entry.request.submission_id
    updateSubmission(entry.scope, id, current => beginSubmissionRetry(current, live.epoch))
    try {
      live.socket.send(JSON.stringify(entry.request))
      awaitSubmission(live, id)
    } catch {
      updateSubmission(entry.scope, id, current => markSubmissionUnknown(current))
    }
    return true
  }, [awaitSubmission, liveSubmission])
  const requestSubmissionStatus = useCallback((id: string, retry: boolean) => {
    const live = liveSubmission()
    if (!live || !live.capability?.status_supported) return false
    const entry = getSubmission(live.scope, id)
    if (!entry || entry.state === 'confirmed') return false
    if (entry.statusRequest && submissionTimersRef.current.has(id)) return false
    const requestId = crypto.randomUUID()
    updateSubmission(live.scope, id, current => beginSubmissionStatus(current, live.epoch, requestId, retry))
    try {
      live.socket.send(JSON.stringify({ type: 'message.submission.status.request', schema_version: 'pdo.message-submission.v1',
        ...submissionOrigin(live.scope), submission_id: id, request_id: requestId }))
      awaitSubmission(live, id)
    } catch {
      updateSubmission(live.scope, id, current => markSubmissionUnknown(current, 'message.status_unavailable'))
    }
    return true
  }, [awaitSubmission, liveSubmission])
  const submitOrdinaryMessage = useCallback((input: OrdinaryMessageInput): OrdinarySubmissionResult => {
    const live = liveSubmission()
    if (!live || !ordinarySubmitAvailable(live.capability)) return { state: 'unavailable', code: 'message.submission_unavailable' }
    const reserved = reserveOrdinarySubmission(live.scope, input, live.epoch, () => crypto.randomUUID(), channel)
    if (reserved.kind === 'invalid') return { state: 'invalid', code: reserved.code }
    if (reserved.kind === 'created' && !sendFrozenSubmission(reserved.entry)) {
      updateSubmission(live.scope, reserved.entry.request.submission_id, entry => markSubmissionUnknown(entry))
    }
    const entry = getSubmission(live.scope, reserved.entry.request.submission_id)!
    return { submissionId: entry.request.submission_id, state: entry.state, created: reserved.kind === 'created' }
  }, [channel, liveSubmission, sendFrozenSubmission])
  const retryOrdinarySubmission = useCallback((id: string) => requestSubmissionStatus(id, true), [requestSubmissionStatus])
  const checkOrdinarySubmission = useCallback((id: string) => requestSubmissionStatus(id, false), [requestSubmissionStatus])
  const captureLegacyAction = useCallback((expectedOrigin: WorkbenchScope): LegacyActionLifetime | null => {
    const live = liveSubmission()
    return live && workbenchViewKey(expectedOrigin) === workbenchViewKey(live.scope) ? live.lifetime : null
  }, [liveSubmission])
  const sendLegacyActionOnce = useCallback(({ kind, input, expectedOrigin, lifetime }: {
    kind: 'command' | 'attachment'; input: SendPdoMessageInput; expectedOrigin: WorkbenchScope; lifetime: LegacyActionLifetime | null
  }): { sent: boolean; outcome?: 'unknown'; code?: string; transport?: 'sent_once' } => {
    const live = liveSubmission()
    if (!live || !lifetime || lifetime !== live.lifetime
      || workbenchViewKey(expectedOrigin) !== workbenchViewKey(live.scope)) return { sent: false, code: 'legacy_action_unavailable' }
    if ((kind === 'command' && (!isOneShotCommand(input.text) || input.attachments?.length))
      || (kind === 'attachment' && !input.attachments?.length)) return { sent: false, code: 'legacy_action_invalid' }
    try {
      live.socket.send(JSON.stringify({ type: 'message', sender: 'user', channel, text: input.text.trim(),
        attachments: input.attachments ?? [], msg_type: input.msgType ?? 'chat', metadata: input.metadata ?? {} }))
      return { sent: true, transport: 'sent_once', outcome: 'unknown' }
    } catch {
      return { sent: false, code: 'legacy_action_outcome_unknown', outcome: 'unknown' }
    }
  }, [channel, liveSubmission])

  useEffect(() => {
    if (!scope || typeof window === 'undefined') {
      setConnectionState('closed')
      setCloseReason(null)
      setMessages([])
      setSchedules([])
      pendingMessagesRef.current = []
      scopeReadyRef.current = false
      return
    }

    let disposed = false
    let snapshotTimer: ReturnType<typeof setTimeout> | undefined
    let membershipRetry: ReturnType<typeof setTimeout> | undefined
    let recoveryAttempts = 0
    let socket: WebSocket | null = null
    setMessages([])
    setSchedules([])
    pendingMessagesRef.current = []
    scopeReadyRef.current = false
    repositoryCursorRef.current = null
    setConnectionState('connecting')
    setCloseReason(null)

    const connect = () => {
      if (
        disposed
        || socket?.readyState === WebSocket.CONNECTING
        || socket?.readyState === WebSocket.OPEN
      ) {
        return
      }

      // A fresh socket must receive its own canonical source history, including deletions while offline.
      setMessages([])
      const nextSocket = new WebSocket(websocketUrl(scope, chatHash, workspaceEventCarrier))
      const epoch = ++generationRef.current
      const capturedOwnerKey = ownerKey
      setGroupChat(null)
      let rosterId: string | null = null
      let selfKey: string | null = null
      let refreshAfterReply = false
      const requestRoster = () => {
        if (!selfKey || !ownerScope || !current() || nextSocket.readyState !== WebSocket.OPEN) return
        if (rosterId) {
          refreshAfterReply = true
          return
        }
        rosterId = crypto.randomUUID()
        nextSocket.send(JSON.stringify({ type: 'thread.participants.request',
          request_id: rosterId, ...submissionOrigin(ownerScope) }))
      }
      socket = nextSocket
      socketRef.current = nextSocket
      scopeReadyRef.current = false
      liveSubmissionRef.current = null
      setSubmissionCapability(null)
      const current = () => !disposed && socketRef.current === nextSocket && socket === nextSocket
        && generationRef.current === epoch && ownerKeyRef.current === capturedOwnerKey
      disconnectInspections(capturedOwnerKey)
      clearTimeout(snapshotTimer)
      let snapshotRequestId: string | null = null
      let initialSnapshot = false
      const snapshotCursors = new Set<string>()
      const clearInspectionVisibility = (inspection: InspectionCapability | null, notice: string | null = null, preserveUnknown = false) => {
        const retained = preserveUnknown ? { ...suspendedInspections.current.requests } : {}
        if (preserveUnknown && inspectionsRef.current.ownerKey === capturedOwnerKey) {
          for (const entry of Object.values(inspectionsRef.current.requests)) {
            if (entry.state === 'unknown' || entry.state === 'pending') retained[entry.request.request_id] = {
              request: entry.request, state: 'unknown', uncertain: true,
            }
          }
        }
        clearTimeout(snapshotTimer)
        snapshotRequestId = null
        initialSnapshot = false
        snapshotCursors.clear()
        disconnectInspections(capturedOwnerKey, true)
        suspendedInspections.current = { ownerKey: capturedOwnerKey, requests: retained }
        if (ownerScope) updateWorkbenchView(ownerScope, {
          selectedResultKey: null, pinnedResultKey: null, followRunId: null, pendingResultKeys: [],
        })
        updateInspections(capturedOwnerKey, s => ({ ...s, capability: inspection, notice }))
      }
      const fetchPage = (cursor: string | null) => {
        if (!current() || !scopeReadyRef.current || !liveSubmissionRef.current?.inspection?.snapshot_supported || snapshotRequestId) return
        if (cursor === null) snapshotCursors.clear()
        if (cursor && snapshotCursors.has(cursor)) {
          updateInspections(capturedOwnerKey, s => ({ ...s, notice: 'The result history returned a repeated page.' }))
          return
        }
        if (cursor) snapshotCursors.add(cursor)
        snapshotRequestId = crypto.randomUUID()
        try {
          nextSocket.send(JSON.stringify({ type: 'tool.snapshot.request', request_id: snapshotRequestId, cursor, limit: 50 }))
          snapshotTimer = setTimeout(() => {
            if (!current() || !snapshotRequestId) return
            snapshotRequestId = null
            updateInspections(capturedOwnerKey, s => ({ ...s, notice: 'Result history timed out. Refresh to try again.' }))
          }, 10_000)
        }
        catch {
          snapshotRequestId = null
          updateInspections(capturedOwnerKey, s => ({ ...s, notice: 'Result history is unavailable.' }))
        }
      }

      const flushPendingMessages = () => {
        const pending = pendingMessagesRef.current.splice(0)
        for (const message of pending) {
          nextSocket.send(JSON.stringify({
            attachments: message.attachments ?? [],
            channel,
            sender: 'user',
            text: message.text,
            type: 'message',
            msg_type: message.msgType || 'chat',
            metadata: message.metadata || {},
          }))
        }
      }

      nextSocket.addEventListener('open', () => {
        if (!current()) {
          return
        }

        setConnectionState('connecting')
      })

      nextSocket.addEventListener('message', (event) => {
        if (!current()) {
          return
        }

        let payload: unknown
        try {
          payload = JSON.parse(event.data)
        } catch {
          return
        }

        if (!isObject(payload) || typeof payload.type !== 'string') {
          return
        }

        if (payload.type === 'scope_ready') {
          const data = isObject(payload.data) ? payload.data : null
          const scopeMatches = data
            && data.organization_public_id === scope.organizationPublicId
            && data.project_public_id === scope.projectPublicId
            && data.session_hash === scope.sessionHash
            && data.chat_hash === chatHash
          if (!scopeMatches) {
            nextSocket.close(SCOPE_NOT_FOUND_CLOSE_CODE, 'WebSocket scope acknowledgement mismatch.')
            return
          }
          scopeReadyRef.current = true
          setConnectionState('open')
          setCloseReason(null)
          authRefreshAttemptedRef.current = false
          const capability = parseSubmissionCapability(data?.message_submission)
          setSubmissionCapability(capability)
          const group = isObject(data.group_chat) ? data.group_chat : null
          if (capturedOwnerKey && group && typeof group.self_key === 'string' && typeof group.can_post === 'boolean') {
            selfKey = group.self_key
            setGroupChat({ ownerKey: capturedOwnerKey, selfKey, canPost: group.can_post, members: [] })
            requestRoster()
          }
          if (ownerScope) {
            const lifetime = { scope: { ...ownerScope }, epoch, token: Symbol() }
            const inspection = parseInspectionCapability(data.file_inspection)
            liveSubmissionRef.current = { socket: nextSocket, scope: ownerScope, epoch, capability, inspection, snapshot: () => fetchPage(null), lifetime, current }
            if (inspection?.snapshot_supported) {
              const restored = suspendedInspections.current.requests
              suspendedInspections.current = { ownerKey: capturedOwnerKey, requests: {} }
              updateInspections(capturedOwnerKey, s => ({ ...s, capability: inspection, requests: { ...restored, ...s.requests } }))
            } else {
              const ambiguous = !inspection || (inspection.scope_kind === 'main' && inspection.reason === 'tool.disabled')
              clearInspectionVisibility(inspection, null, ambiguous)
            }
            if (inspection?.snapshot_supported && !initialSnapshot) { initialSnapshot = true; fetchPage(null) }
            for (const entry of Object.values(useChatSubmissionStore.getState().entries)) {
              if (workbenchViewKey(entry.scope) === capturedOwnerKey && (entry.state === 'pending' || entry.state === 'unknown')) {
                updateSubmission(entry.scope, entry.request.submission_id, value => ({ ...markSubmissionUnknown(value), statusRequest: null }))
                requestSubmissionStatus(entry.request.submission_id, false)
              }
            }
          }
          flushPendingMessages()
          return
        }

        if (payload.type === 'thread.participants' || payload.type === 'thread.participants.unavailable') {
          if (!selfKey || !rosterId || payload.request_id !== rosterId
            || payload.organization_public_id !== scope.organizationPublicId
            || payload.project_public_id !== scope.projectPublicId
            || payload.session_hash !== scope.sessionHash || payload.chat_hash !== chatHash) return
          rosterId = null
          const members = payload.type === 'thread.participants' ? readParticipants(payload.items, selfKey) : null
          // A new, authenticated team snapshot proves the membership store
          // recovered. A later outage gets its own bounded retry budget.
          if (members) recoveryAttempts = 0
          const self = members?.find(item => item.key === selfKey)
          setGroupChat(last => last && last.ownerKey === capturedOwnerKey && last.selfKey === selfKey
            ? { ...last, members: members ?? [], unavailable: !members, canPost: self ? self.role !== 'viewer' : last.canPost }
            : last)
          if (refreshAfterReply) {
            refreshAfterReply = false
            requestRoster()
          }
          return
        }
        if (payload.type === 'thread.write_denied'
          || (payload.type === 'message.submit.rejected' && isObject(payload.error) && payload.error.code === 'message.write_denied')) {
          setGroupChat(last => last && { ...last, canPost: false })
        }

        if (payload.type.startsWith('tool.')) {
          const live = liveSubmission()
          if (!live?.inspection?.snapshot_supported || live.inspection.scope_kind !== 'main') return
          const currentCapability = live.inspection
          const clearDeniedAccess = (reason: InspectionCapability['reason'], message: string) => {
            const disabled = { ...currentCapability, request_supported: false, lookup_supported: false,
              cancel_supported: false, snapshot_supported: false, reason }
            live.inspection = disabled
            clearInspectionVisibility(disabled, message, reason === 'tool.disabled')
          }
          if (payload.type.startsWith('tool.inspect_file.')) {
            const requestId = typeof payload.request_id === 'string' ? payload.request_id.toLowerCase() : null
            const receipt = parseFileInspectionReceipt(payload, live.scope, requestId)
            if (!receipt) return
            const cancelling = requestId && Object.values(inspectionsRef.current.requests).find(entry => entry.cancellation?.id === requestId)
            if (requestId && (cancelling || inspectionsRef.current.requests[requestId]) && receipt.type === 'tool.inspect_file.rejected'
              && ['tool.operator_required', 'tool.local_runtime_required'].includes(receipt.error.code)) {
              clearDeniedAccess(receipt.error.code, receipt.error.message)
              return
            }
            if (cancelling && (receipt.type === 'tool.inspect_file.rejected' || receipt.type === 'tool.inspect_file.unknown')) {
              clearInspectionTimer(requestId)
              const rejected = receipt.type === 'tool.inspect_file.rejected'
              updateInspections(capturedOwnerKey, s => ({ ...s, requests: { ...s.requests,
                [cancelling.request.request_id]: { ...cancelling, cancellation: { id: requestId,
                  phase: rejected ? 'denied' : 'unknown', message: rejected ? 'Cancellation rejected. ' + receipt.error.message : 'Cancellation outcome unknown.' } },
              } }))
              return
            }
            if (!requestId) {
              if (receipt.type === 'tool.inspect_file.rejected') updateInspections(capturedOwnerKey, s => ({ ...s, notice: receipt.error.message }))
              return
            }
            updateInspections(capturedOwnerKey, s => {
              const entry = s.requests[requestId]
              if (!entry) return s
              const next = applyInspectionReceipt(entry, receipt)
              if (next === entry) return s
              clearInspectionTimer(requestId)
              return { ...s, ...reconcileInspectionResults({ ...s.requests, [requestId]: next }, s.results) }
            })
            return
          }
          const frame = parseWorkbenchToolFrame(payload, { scopeReady: scopeReadyRef.current, scope: live.scope, snapshotRequestId })
          if (!frame) return
          if (frame.replay) { clearTimeout(snapshotTimer); snapshotRequestId = null }
          if (frame.error && ['tool.operator_required','tool.local_runtime_required','tool.scope_not_found',
            'tool.resource_denied','tool.authorization_revoked','tool.disabled'].includes(frame.error.code)) {
            clearDeniedAccess(frame.error.code, frame.error.message)
            return
          }
          updateInspections(capturedOwnerKey, s => {
            let results = s.results
            for (const event of frame.events) results = mergeWorkbenchResult(results, event, frame.replay)
            const bound = reconcileInspectionResults(s.requests, results)
            for (const prior of Object.values(s.requests)) {
              if (prior.cancellation && !bound.requests[prior.request.request_id]?.cancellation) clearInspectionTimer(prior.cancellation.id)
            }
            const view = getWorkbenchView(live.scope)
            return { ...s, requests: bound.requests, results: retainResultWindow(bound.results, [view.pinnedResultKey,view.selectedResultKey]),
              notice: frame.error?.message ?? (frame.replay ? null : s.notice) }
          })
          if (frame.replay && frame.nextCursor) fetchPage(frame.nextCursor)
          return
        }

        if (payload.type.startsWith('message.submit.') || payload.type.startsWith('message.submission.status')) {
          const live = liveSubmission()
          if (!live?.capability || typeof payload.submission_id !== 'string') return
          const before = getSubmission(live.scope, payload.submission_id)
          if (!before) return
          let changed = false
          const next = updateSubmission(live.scope, payload.submission_id, entry => {
            const reduced = reduceSubmissionFrame(entry, payload, { scope: live.scope, epoch })
            changed = reduced !== entry
            return reduced
          })
          if (!changed || !next) return
          clearSubmissionTimer(payload.submission_id)
          if (next.state === 'confirmed') clearDraftIfRevision({ userId: next.scope.userId,
            organizationPublicId: next.scope.organizationPublicId, projectPublicId: next.scope.projectPublicId,
            sessionHash: next.scope.sessionHash, conversationId: next.scope.chatHash, surface: 'workbench' }, next.draftRevision)
          if (payload.type === 'message.submission.status' && payload.state === 'not_found'
            && before.statusRequest?.retry && next.state !== 'confirmed') sendFrozenSubmission(next)
          return
        }

        if (payload.type === 'history_batch' && Array.isArray(payload.messages)) {
          const incoming = payload.messages
            .map(normalizeMessage)
            .filter((message): message is PdoRoomMessage => Boolean(message))
            .filter((message) => message.channel === channel)
          setMessages((current) => mergeMessages(current, incoming))
          return
        }

        if (payload.type === 'schedules' && Array.isArray(payload.data)) {
          const incoming = payload.data
            .map(normalizeSchedule)
            .filter((schedule): schedule is PdoSchedule => Boolean(schedule))
            .filter((schedule) => schedule.channel === channel)
          setSchedules(incoming)
          return
        }

        if (payload.type === 'status' && isObject(payload.data)) {
          requestRoster()
          queryClient.setQueryData(
            roomAgentStatusQueryKey(scope),
            parseRoomLiveAgents(payload.data as RoomAgentStatusResponse),
          )
          return
        }

        if (
          payload.type === 'repository_changed'
          || payload.type === 'repository_watch_ready'
        ) {
          const data = isObject(payload.data) ? payload.data : null
          const scopeMatches = data
            && data.organization_public_id === scope.organizationPublicId
            && data.project_public_id === scope.projectPublicId
            && data.session_hash === scope.sessionHash
            && data.chat_hash === chatHash
          const authorityMatches = data
            && data.repository_public_id === repositoryPublicId
            && data.repository_attachment_public_id === repositoryAttachmentPublicId
          const epoch = data && typeof data.epoch === 'string'
            && /^[0-9a-f]{32}$/.test(data.epoch)
            ? data.epoch
            : null
          const generation = data && typeof data.generation === 'number'
            && Number.isSafeInteger(data.generation)
            && data.generation >= 0
            ? data.generation
            : null
          if (!scopeMatches || !authorityMatches || epoch === null || generation === null) {
            if (workspaceEventCarrierRef.current) {
              const previous = repositoryCursorRef.current
              const staleCursor: ProjectWorkspaceWatchCursor = {
                epoch: previous?.epoch ?? epoch ?? 'unavailable',
                generation: previous?.generation ?? generation ?? 0,
                reason: 'protocol_error',
                repositoryAttachmentPublicId: repositoryAttachmentPublicId ?? '',
                repositoryPublicId: repositoryPublicId ?? '',
                state: 'stale',
              }
              repositoryCursorRef.current = staleCursor
              queryClient.setQueryData(
                QUERY_KEYS.projectWorkspace.watchCursor(scope),
                staleCursor,
              )
            }
            return
          }
          const localPrevious = repositoryCursorRef.current
          const localAuthorityMatches = localPrevious
            && localPrevious.repositoryPublicId === repositoryPublicId
            && localPrevious.repositoryAttachmentPublicId === repositoryAttachmentPublicId
          if (
            payload.type === 'repository_changed'
            && (!localAuthorityMatches || localPrevious.epoch !== epoch)
          ) {
            const staleCursor: ProjectWorkspaceWatchCursor = {
              epoch,
              generation,
              reason: 'protocol_error',
              repositoryAttachmentPublicId: repositoryAttachmentPublicId ?? '',
              repositoryPublicId: repositoryPublicId ?? '',
              state: 'stale',
            }
            repositoryCursorRef.current = staleCursor
            if (workspaceEventCarrierRef.current) {
              queryClient.setQueryData(
                QUERY_KEYS.projectWorkspace.watchCursor(scope),
                staleCursor,
              )
            }
            return
          }
          if (
            payload.type === 'repository_changed'
            && localPrevious?.epoch === epoch
            && generation <= localPrevious.generation
          ) return
          const nextCursor: ProjectWorkspaceWatchCursor = {
            epoch,
            generation,
            repositoryAttachmentPublicId: repositoryAttachmentPublicId ?? '',
            repositoryPublicId: repositoryPublicId ?? '',
            state: 'reconciling',
          }
          repositoryCursorRef.current = nextCursor
          if (!workspaceEventCarrierRef.current) return
          const cursorKey = QUERY_KEYS.projectWorkspace.watchCursor(scope)
          const previous = queryClient.getQueryData<ProjectWorkspaceWatchCursor>(cursorKey)
          const previousAuthorityMatches = previous
            && previous.repositoryPublicId === repositoryPublicId
            && previous.repositoryAttachmentPublicId === repositoryAttachmentPublicId
          if (
            payload.type === 'repository_changed'
            && previousAuthorityMatches
            && previous.epoch === epoch
            && generation <= previous.generation
          ) return
          queryClient.setQueryData(cursorKey, nextCursor)
          return
        }

        if (payload.type === 'repository_watch_unavailable') {
          const data = isObject(payload.data) ? payload.data : null
          const scopeMatches = data
            && data.organization_public_id === scope.organizationPublicId
            && data.project_public_id === scope.projectPublicId
            && data.session_hash === scope.sessionHash
            && data.chat_hash === chatHash
          if (!scopeMatches) return
          const cursorKey = QUERY_KEYS.projectWorkspace.watchCursor(scope)
          const previous = queryClient.getQueryData<ProjectWorkspaceWatchCursor>(cursorKey)
          const epoch = typeof data.epoch === 'string'
            && /^[0-9a-f]{32}$/.test(data.epoch)
            ? data.epoch
            : previous?.epoch ?? 'unavailable'
          const nextCursor: ProjectWorkspaceWatchCursor = {
            epoch,
            generation: previous?.generation ?? 0,
            reason: 'watch_unavailable',
            repositoryAttachmentPublicId: repositoryAttachmentPublicId ?? '',
            repositoryPublicId: repositoryPublicId ?? '',
            state: 'stale',
          }
          repositoryCursorRef.current = nextCursor
          if (workspaceEventCarrierRef.current) queryClient.setQueryData(cursorKey, nextCursor)
          return
        }

        if (payload.type === 'agents') {
          if (payload.action === 'snapshot') {
            return
          }
          void queryClient.invalidateQueries({
            queryKey: roomInvocationOptionsQueryKey(scope),
          })
          return
        }

        if (payload.type === 'schedule') {
          const schedule = normalizeSchedule(payload.data)
          if (!schedule || schedule.channel !== channel) {
            return
          }

          if (payload.action === 'delete') {
            setSchedules((current) => current.filter((item) => item.id !== schedule.id))
            return
          }

          setSchedules((current) => {
            const withoutCurrent = current.filter((item) => item.id !== schedule.id)
            return [...withoutCurrent, schedule].sort((a, b) => (a.next_run ?? 0) - (b.next_run ?? 0))
          })
          return
        }

        if (payload.type === 'message') {
          const message = normalizeMessage(payload.data)
          if (message?.channel === channel) {
            setMessages((current) => mergeMessages(current, [message]))
          }
          return
        }

        if (payload.type === 'edit' || payload.type === 'message_update') {
          const message = normalizeMessage(payload.message)
          if (message?.channel === channel) {
            setMessages((current) => mergeMessages(current, [message]))
          }
          return
        }

        if (payload.type === 'clear') {
          const clearChannel = typeof payload.channel === 'string' ? payload.channel : undefined
          if (!clearChannel || clearChannel === channel) {
            setMessages([])
          }
          return
        }

        if (payload.type === 'delete' && Array.isArray(payload.ids)) {
          const deletedIds = new Set(payload.ids.map(String))
          setMessages((current) =>
            current.filter((message) =>
              message.id === undefined ? true : !deletedIds.has(String(message.id))
            )
          )
        }
      })

      nextSocket.addEventListener('close', (event) => {
        if (current()) {
          clearTimeout(snapshotTimer)
          disconnectInspections(capturedOwnerKey, event.code === AUTH_REJECTED_CLOSE_CODE || event.code === SCOPE_NOT_FOUND_CLOSE_CODE)
          scopeReadyRef.current = false
          liveSubmissionRef.current = null
          setSubmissionCapability(null)
          for (const entry of Object.values(useChatSubmissionStore.getState().entries)) {
            if (workbenchViewKey(entry.scope) === capturedOwnerKey && entry.state !== 'confirmed') {
              clearSubmissionTimer(entry.request.submission_id)
              updateSubmission(entry.scope, entry.request.submission_id, value => ({ ...markSubmissionUnknown(value), statusRequest: null }))
            }
          }
          setConnectionState('closed')
          setGroupChat(null)
          if (event.code === AUTH_REJECTED_CLOSE_CODE || event.code === SCOPE_NOT_FOUND_CLOSE_CODE) {
            setMessages([])
            setSchedules([])
          } else if (event.code === 1013 && recoveryAttempts < 2) {
            clearTimeout(membershipRetry)
            membershipRetry = setTimeout(connect, 1000 * (1 + 2 * recoveryAttempts++))
          }
          if (event.code === AUTH_REJECTED_CLOSE_CODE) {
            setCloseReason({
              code: AUTH_REJECTED_CLOSE_CODE,
              kind: 'auth_rejected',
              reason: event.reason || 'Session was rejected.',
            })
            authRefreshAttemptedRef.current = true
          } else if (event.code === SCOPE_NOT_FOUND_CLOSE_CODE) {
            setCloseReason({
              code: SCOPE_NOT_FOUND_CLOSE_CODE,
              kind: 'scope_not_found',
              reason: event.reason || 'Session scope was not found.',
            })
          } else {
            setCloseReason({
              code: event.code,
              kind: 'transport_closed',
              reason: event.reason || 'WebSocket closed.',
            })
          }
        }
        if (socketRef.current === nextSocket) {
          socketRef.current = null
        }
      })

      nextSocket.addEventListener('error', () => {
        if (current()) {
          clearTimeout(snapshotTimer)
          disconnectInspections(capturedOwnerKey)
          scopeReadyRef.current = false
          liveSubmissionRef.current = null
          setSubmissionCapability(null)
          for (const entry of Object.values(useChatSubmissionStore.getState().entries)) {
            if (workbenchViewKey(entry.scope) === capturedOwnerKey) {
              clearSubmissionTimer(entry.request.submission_id)
              updateSubmission(entry.scope, entry.request.submission_id, value => ({ ...markSubmissionUnknown(value), statusRequest: null }))
            }
          }
          setConnectionState('closed')
          setCloseReason((current) => current ?? {
            code: 0,
            kind: 'transport_closed',
            reason: 'WebSocket connection failed.',
          })
        }
      })
    }

    const handleOnline = () => {
      if (
        disposed
        || socket?.readyState === WebSocket.CONNECTING
        || socket?.readyState === WebSocket.OPEN
      ) return
      setConnectionState('connecting')
      setCloseReason(null)
      connect()
    }

    window.addEventListener('online', handleOnline)
    connect()

    const dispose = () => {
      clearTimeout(membershipRetry)
      clearTimeout(snapshotTimer)
      disconnectInspections(ownerKey)
      setGroupChat(null)
      disposed = true
      generationRef.current += 1
      liveSubmissionRef.current = null
      scopeReadyRef.current = false
      setSubmissionCapability(null)
      for (const id of submissionTimersRef.current.keys()) clearSubmissionTimer(id)
      for (const entry of Object.values(useChatSubmissionStore.getState().entries)) {
        if (workbenchViewKey(entry.scope) === ownerKey && entry.state === 'pending') {
          updateSubmission(entry.scope, entry.request.submission_id, markSubmissionUnknown)
        }
      }
      window.removeEventListener('online', handleOnline)
      if (socketRef.current === socket) {
        socketRef.current = null
      }
      if (socket && socket.readyState !== WebSocket.CLOSED && socket.readyState !== WebSocket.CLOSING) {
        socket.close()
      }
    }
    const unregisterReset = registerSubmissionReset(() => { dispose(); disconnectInspections(ownerKey, true) })
    return () => { unregisterReset(); dispose() }
  }, [
    accountId,
    channel,
    chatHash,
    connectionAttempt,
    queryClient,
    repositoryAttachmentPublicId,
    repositoryPublicId,
    scope?.sessionHash,
    scope?.organizationPublicId,
    scope?.projectPublicId,
    workspaceEventCarrier,
    clearSubmissionTimer, liveSubmission, ownerKey, requestSubmissionStatus, sendFrozenSubmission,
    clearInspectionTimer, disconnectInspections, updateInspections,
  ])

  useEffect(() => {
    if (
      !workspaceEventCarrier
      || !scope
      || !repositoryAttachmentPublicId
      || !repositoryPublicId
    ) return
    const cursorKey = QUERY_KEYS.projectWorkspace.watchCursor(scope)
    const previous = queryClient.getQueryData<ProjectWorkspaceWatchCursor>(cursorKey)
    queryClient.setQueryData(cursorKey, {
      epoch: previous?.epoch ?? 'connecting',
      generation: previous?.generation ?? 0,
      reason: 'connecting',
      repositoryAttachmentPublicId,
      repositoryPublicId,
      state: 'stale',
    } satisfies ProjectWorkspaceWatchCursor)
  }, [
    queryClient,
    repositoryAttachmentPublicId,
    repositoryPublicId,
    scope?.organizationPublicId,
    scope?.projectPublicId,
    scope?.sessionHash,
    workspaceEventCarrier,
  ])

  const sendMessage = useCallback(
    ({ text, attachments = [], msgType, metadata }: SendPdoMessageInput) => {
      const trimmedText = text.trim()

      if (!trimmedText && attachments.length === 0) {
        return false
      }

      const socket = socketRef.current
      const payload: SendPdoMessageInput = {
        attachments,
        text: trimmedText,
        msgType: msgType || 'chat',
        metadata: metadata || {},
      }

      if (socket?.readyState === WebSocket.OPEN) {
        if (!scopeReadyRef.current) {
          pendingMessagesRef.current.push(payload)
          return true
        }
        socket.send(JSON.stringify({
          attachments: payload.attachments,
          text: payload.text,
          msg_type: payload.msgType || 'chat',
          metadata: payload.metadata || {},
          channel,
          sender: 'user',
          type: 'message',
        }))
        return true
      }

      if (socket?.readyState === WebSocket.CONNECTING) {
        pendingMessagesRef.current.push(payload)
        return true
      }

      return false
    },
    [channel]
  )

  const applySchedule = useCallback((schedule: PdoSchedule) => {
    if (schedule.channel !== channel) {
      return
    }

    setSchedules((current) => {
      const withoutCurrent = current.filter((item) => item.id !== schedule.id)
      return [...withoutCurrent, schedule].sort((a, b) => (a.next_run ?? 0) - (b.next_run ?? 0))
    })
  }, [channel])

  return {
    inspectionOwnerKey: ownerKey,
    groupChat: connectionState === 'open' && groupChat?.ownerKey === ownerKey ? groupChat : null,
    inspections: inspections.ownerKey === ownerKey ? inspections : null,
    requestFileInspection,
    retryFileInspection,
    checkFileInspections,
    cancelFileInspection,
    captureLegacyAction,
    checkOrdinarySubmission,
    applySchedule,
    closeReason,
    connectionState,
    messages,
    reconnect,
    schedules,
    sendMessage,
    sendLegacyActionOnce,
    submissionCapability,
    submissionStates,
    submitOrdinaryMessage,
    retryOrdinarySubmission,
  }
}
