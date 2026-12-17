/**
 * Adapted from OpenAgents use-thread-view-state.ts at 4d8890c382ae0951ee29090ace8d292232099a3c.
 * Apache-2.0; provenance and changes: ../../third-party/openagents/README.md.
 * PDO uses complete room ownership and ephemeral state; browser handles stay with the visible pane.
 */
import { THREAD_DOCK_DEFAULT_PERCENT, THREAD_DOCK_MAX_PERCENT, THREAD_DOCK_MIN_PERCENT } from './thread-work-dock.ts'

export type WorkbenchScope = Readonly<{
  userId: string
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
  chatHash: string
}>

export type WorkbenchMode = 'workspace' | 'computer'
export type WorkDestination = 'none' | 'files' | 'agents' | 'activity'
  | 'browser' | 'image' | 'tasker' | 'notes' | 'terminal' | 'reactFlow' | 'jsonEditor'
  | 'projectFiles' | 'canvas'

export type ThreadCanvas = { id: string; number: number; notes: string; x: number; y: number }

export type WorkbenchView = {
  mode: WorkbenchMode
  destination: WorkDestination
  conversationPercent: number
  focus: 'conversation' | 'work'
  selectedResultKey: string | null
  pinnedResultKey: string | null
  followRunId: string | null
  pendingResultKeys: string[]
  messageScrollAnchor: string | null
  lastWorkDestination: Exclude<WorkDestination, 'none'>
  threadListWidth: number | undefined
  dockResized: boolean
  dockPercent: number
  dockRestorePercent: number | null
  projectFileId: string | null
  canvases: ThreadCanvas[]
  activeCanvasId: string | null
}

export type AgentCreationDraft = {
  executionOptionId: string
  expectedExecutionRevision: string
  connectionId: string
  harnessId: string
  instruction: string
  label: string
  model: string
  name: string
  provider: string
  role: 'worker' | 'manager' | 'principal'
  variantId: string
}

export function defaultAgentCreationDraft(): AgentCreationDraft {
  return { executionOptionId: '', expectedExecutionRevision: '', connectionId: '', harnessId: '',
    instruction: '', label: '', model: '', name: '', provider: '', role: 'worker', variantId: '' }
}

export type AgentCreationSession = {
  origin: WorkbenchScope
  draft: AgentCreationDraft
  step: 'identity' | 'binding' | 'review'
  open: boolean
}

export function workbenchViewKey(scope: WorkbenchScope): string | null {
  const parts = [scope.userId, scope.organizationPublicId, scope.projectPublicId,
    scope.sessionHash, scope.chatHash]
  return parts.every((part) => typeof part === 'string' && part.trim())
    ? JSON.stringify(parts) : null
}

export function initialWorkbenchView(): WorkbenchView {
  return {
    mode: 'workspace', destination: 'none', conversationPercent: 60, focus: 'conversation',
    selectedResultKey: null, pinnedResultKey: null, followRunId: null,
    pendingResultKeys: [], messageScrollAnchor: null,
    threadListWidth: undefined, dockResized: false,
    lastWorkDestination: 'projectFiles', dockPercent: THREAD_DOCK_DEFAULT_PERCENT, dockRestorePercent: null,
    projectFileId: null, canvases: [], activeCanvasId: null,
  }
}

/** Copy only owned metadata; caller objects and unexpected fields never enter the cache. */
export function patchWorkbenchView(current: WorkbenchView, patch: Partial<WorkbenchView>): WorkbenchView {
  const width = patch.conversationPercent
  const dockPercent = patch.dockPercent
  const destination = patch.destination ?? current.destination
  return {
    mode: patch.mode ?? current.mode,
    destination,
    conversationPercent: typeof width === 'number' && Number.isFinite(width)
      ? Math.max(25, Math.min(75, width)) : current.conversationPercent,
    focus: patch.focus ?? current.focus,
    selectedResultKey: patch.selectedResultKey === undefined ? current.selectedResultKey : patch.selectedResultKey,
    pinnedResultKey: patch.pinnedResultKey === undefined ? current.pinnedResultKey : patch.pinnedResultKey,
    followRunId: patch.followRunId === undefined ? current.followRunId : patch.followRunId,
    pendingResultKeys: [...(patch.pendingResultKeys ?? current.pendingResultKeys)],
    messageScrollAnchor: patch.messageScrollAnchor === undefined ? current.messageScrollAnchor : patch.messageScrollAnchor,
    lastWorkDestination: destination === 'none' ? patch.lastWorkDestination ?? current.lastWorkDestination : destination,
    threadListWidth: typeof patch.threadListWidth === 'number' && Number.isFinite(patch.threadListWidth)
      ? patch.threadListWidth : current.threadListWidth,
    dockResized: patch.dockResized ?? current.dockResized,
    dockPercent: typeof dockPercent === 'number' && Number.isFinite(dockPercent)
      ? Math.min(THREAD_DOCK_MAX_PERCENT, Math.max(THREAD_DOCK_MIN_PERCENT, dockPercent))
      : current.dockPercent,
    dockRestorePercent: patch.dockRestorePercent === undefined ? current.dockRestorePercent : patch.dockRestorePercent,
    projectFileId: patch.projectFileId === undefined ? current.projectFileId : patch.projectFileId,
    canvases: (patch.canvases ?? current.canvases).map((canvas) => ({ ...canvas })),
    activeCanvasId: patch.activeCanvasId === undefined ? current.activeCanvasId : patch.activeCanvasId,
  }
}
