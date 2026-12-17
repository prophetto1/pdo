/**
 * Adapted from OpenAgents use-thread-view-state.ts at 4d8890c382ae0951ee29090ace8d292232099a3c.
 * Apache-2.0; provenance and changes: ../../third-party/openagents/README.md.
 * Retains per-key cache/manual-default precedence. Persistence and live-browser state excluded.
 */
import { createStore } from 'zustand/vanilla'

import {
  initialWorkbenchView,
  patchWorkbenchView,
  workbenchViewKey,
  type AgentCreationSession,
  type WorkbenchScope,
  type WorkbenchView,
} from '../lib/workbench-view-state.ts'

type ViewEntry = { value: WorkbenchView; manual: boolean; lifetime: symbol }
type ProjectScope = Pick<WorkbenchScope, 'userId' | 'organizationPublicId' | 'projectPublicId'>
type WorkbenchState = {
  views: Record<string, ViewEntry>
  agentCreation: Record<string, AgentCreationSession>
  lastThreads: Record<string, WorkbenchScope>
}

const store = createStore<WorkbenchState>(() => ({ views: {}, agentCreation: {}, lastThreads: {} }))
const newEntry = (): ViewEntry => ({ value: initialWorkbenchView(), manual: false, lifetime: Symbol() })

// A navigation hint only. The normal project and room access checks still run on return.
const projectKey = ({ userId, organizationPublicId, projectPublicId }: ProjectScope) =>
  JSON.stringify([userId, organizationPublicId, projectPublicId])

export function lastProjectThread(scope: ProjectScope) {
  const thread = store.getState().lastThreads[projectKey(scope)]
  return thread ? { sessionHash: thread.sessionHash, chatHash: thread.chatHash } : null
}

function forgetThread(scope: WorkbenchScope) {
  const project = projectKey(scope)
  const saved = store.getState().lastThreads[project]
  if (!saved || workbenchViewKey(saved) !== workbenchViewKey(scope)) return
  const lastThreads = { ...store.getState().lastThreads }
  delete lastThreads[project]
  store.setState({ lastThreads })
}

export type WorkbenchScopeSnapshot = {
  view: WorkbenchView
  creationDraft: AgentCreationSession | null
}

function copyCreation(session: AgentCreationSession): AgentCreationSession {
  const { origin, draft, step, open } = session
  return {
    origin: {
      userId: origin.userId, organizationPublicId: origin.organizationPublicId,
      projectPublicId: origin.projectPublicId, sessionHash: origin.sessionHash, chatHash: origin.chatHash,
    },
    draft: {
      executionOptionId: draft.executionOptionId, connectionId: draft.connectionId,
      expectedExecutionRevision: draft.expectedExecutionRevision,
      harnessId: draft.harnessId, instruction: draft.instruction, label: draft.label,
      model: draft.model, name: draft.name, provider: draft.provider, role: draft.role, variantId: draft.variantId,
    },
    step, open,
  }
}

export function getWorkbenchView(scope: WorkbenchScope): WorkbenchView {
  const key = workbenchViewKey(scope)
  const value = key ? store.getState().views[key]?.value : undefined
  return value ? patchWorkbenchView(value, {}) : initialWorkbenchView()
}

function updateView(scope: WorkbenchScope, patch: Partial<WorkbenchView>, manual: boolean) {
  const key = workbenchViewKey(scope)
  if (!key) return
  store.setState((state) => {
    const previous = state.views[key] ?? newEntry()
    if (!manual && previous.manual) return state
    return { views: { ...state.views, [key]: {
      ...previous, value: patchWorkbenchView(previous.value, patch), manual: previous.manual || manual,
    } } }
  })
}

export function updateWorkbenchView(scope: WorkbenchScope, patch: Partial<WorkbenchView>): void {
  updateView(scope, patch, true)
}

/** A late automatic default cannot replace an explicit choice during this in-memory lifetime. */
export function applyWorkbenchViewDefault(scope: WorkbenchScope, patch: Partial<WorkbenchView>): void {
  updateView(scope, patch, false)
}

export function getAgentCreationDraft(scope: WorkbenchScope): AgentCreationSession | null {
  const key = workbenchViewKey(scope)
  const draft = key ? store.getState().agentCreation[key] : undefined
  return draft ? copyCreation(draft) : null
}

export function setAgentCreationDraft(scope: WorkbenchScope, draft: AgentCreationSession): void {
  const key = workbenchViewKey(scope)
  if (!key || workbenchViewKey(draft.origin) !== key) return
  store.setState((state) => ({ agentCreation: { ...state.agentCreation, [key]: copyCreation(draft) } }))
}

export function discardAgentCreationDraft(scope: WorkbenchScope): void {
  const key = workbenchViewKey(scope)
  if (!key) return
  store.setState((state) => {
    const agentCreation = { ...state.agentCreation }
    delete agentCreation[key]
    return { agentCreation }
  })
}

export function clearWorkbenchScope(scope: WorkbenchScope): void {
  const key = workbenchViewKey(scope)
  if (!key) return
  forgetThread(scope)
  store.setState((state) => {
    const views = { ...state.views }
    const agentCreation = { ...state.agentCreation }
    delete views[key]
    delete agentCreation[key]
    return { views, agentCreation }
  })
}

export function resetWorkbenchViewStore(): void {
  store.setState({ views: {}, agentCreation: {}, lastThreads: {} })
}

/**
 * F2 subscribes on scope entry and unsubscribes on exit. Emit defensive display snapshots;
 * commands still write through this store. No polling or second state authority is needed.
 */
export function subscribeWorkbenchScope(
  scope: WorkbenchScope,
  onChange: (snapshot: WorkbenchScopeSnapshot) => void,
): () => void {
  const capturedScope = { ...scope }
  const key = workbenchViewKey(capturedScope)
  const emit = () => onChange({
    view: getWorkbenchView(capturedScope), creationDraft: getAgentCreationDraft(capturedScope),
  })
  const unsubscribe = key ? store.subscribe((state, previous) => {
    if (state.views[key] !== previous.views[key] || state.agentCreation[key] !== previous.agentCreation[key]) emit()
  }) : () => {}
  emit()
  return unsubscribe
}

/** Bind delayed UI actions to the original scope and lifetime, never a later active room. */
export function createWorkbenchViewActions(scope: WorkbenchScope) {
  const capturedScope = { ...scope }
  const key = workbenchViewKey(capturedScope)
  if (key && !store.getState().views[key]) {
    store.setState((state) => ({ views: { ...state.views, [key]: newEntry() } }))
  }
  const lifetime = key ? store.getState().views[key]?.lifetime : undefined
  const active = () => Boolean(key && lifetime && store.getState().views[key]?.lifetime === lifetime)
  return {
    rememberThread: () => {
      if (!active()) return
      store.setState(({ lastThreads }) => ({
        lastThreads: { ...lastThreads, [projectKey(capturedScope)]: capturedScope },
      }))
    },
    forgetThread: () => {
      if (active()) forgetThread(capturedScope)
    },
    update: (patch: Partial<WorkbenchView>) => {
      if (active()) updateWorkbenchView(capturedScope, patch)
    },
    applyDefault: (patch: Partial<WorkbenchView>) => {
      if (active()) applyWorkbenchViewDefault(capturedScope, patch)
    },
    setCreationDraft: (draft: AgentCreationSession) => {
      if (active()) setAgentCreationDraft(capturedScope, draft)
    },
    discardCreationDraft: () => {
      if (active()) discardAgentCreationDraft(capturedScope)
    },
  }
}
