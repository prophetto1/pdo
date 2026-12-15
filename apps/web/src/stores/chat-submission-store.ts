import { create } from 'zustand'
import { workbenchViewKey, type WorkbenchScope } from '../lib/workbench-view-state.ts'
import { createSubmissionRequest, type OrdinaryMessageInput, type SubmissionEntry } from '../lib/chat-submission-state.ts'

type PendingState = { entries: Record<string, SubmissionEntry>; revisions: Record<string, string> }
export const useChatSubmissionStore = create<PendingState>(() => ({ entries: {}, revisions: {} }))
const resets = new Set<() => void>()
export const submissionKey = (scope: WorkbenchScope, id: string) => JSON.stringify([workbenchViewKey(scope), id])
const revisionKey = (scope: WorkbenchScope, revision: number) => JSON.stringify([workbenchViewKey(scope), revision])
const copy = (entry: SubmissionEntry): SubmissionEntry => structuredClone(entry)

export function getSubmission(scope: WorkbenchScope, id: string): SubmissionEntry | null {
  const entry = useChatSubmissionStore.getState().entries[submissionKey(scope, id)]
  return entry ? copy(entry) : null
}
export function getSubmissionForRevision(scope: WorkbenchScope, revision: number): SubmissionEntry | null {
  const state = useChatSubmissionStore.getState()
  const entry = state.entries[state.revisions[revisionKey(scope, revision)]]
  return entry ? copy(entry) : null
}
export function reserveOrdinarySubmission(scope: WorkbenchScope, input: OrdinaryMessageInput, epoch: number,
  makeId: () => string, channel = 'general'):
  { kind: 'created' | 'existing'; entry: SubmissionEntry } | { kind: 'invalid'; code: string } {
  const existing = getSubmissionForRevision(scope, input.draftRevision)
  const id = existing?.request.submission_id ?? makeId()
  const normalized = createSubmissionRequest(scope, id, input, channel)
  if ('code' in normalized) return { kind: 'invalid', code: normalized.code }
  if (existing) return JSON.stringify(existing.request) === JSON.stringify(normalized.request)
    ? { kind: 'existing', entry: existing } : { kind: 'invalid', code: 'message.draft_revision_conflict' }
  const entry: SubmissionEntry = { scope: { ...scope }, request: normalized.request,
    draftRevision: input.draftRevision, epoch, state: 'pending', hadUncertainty: false,
    receipt: null, error: null, statusRequest: null }
  const key = submissionKey(scope, id)
  useChatSubmissionStore.setState(state => ({ entries: { ...state.entries, [key]: entry },
    revisions: { ...state.revisions, [revisionKey(scope, input.draftRevision)]: key } }))
  return { kind: 'created', entry: copy(entry) }
}
export function updateSubmission(scope: WorkbenchScope, id: string, update: (entry: SubmissionEntry) => SubmissionEntry): SubmissionEntry | null {
  const key = submissionKey(scope, id)
  let result: SubmissionEntry | null = null
  useChatSubmissionStore.setState(state => {
    const previous = state.entries[key]
    if (!previous) return state
    const next = update(previous)
    result = copy(next)
    return next === previous ? state : { entries: { ...state.entries, [key]: next } }
  })
  return result
}
/** The existing reset hub invalidates active hook lifetimes before erasing bodies. */
export function registerSubmissionReset(dispose: () => void): () => void {
  resets.add(dispose)
  return () => { resets.delete(dispose) }
}
export function resetChatSubmissionStore() {
  for (const dispose of [...resets]) dispose()
  useChatSubmissionStore.setState({ entries: {}, revisions: {} })
}
