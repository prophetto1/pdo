/**
 * Focused tests for bounded PDO client stores.
 * Run: node --experimental-strip-types --test apps/web/src/stores/client-stores.test.ts
 */
import assert from 'node:assert/strict'
import { beforeEach, describe, it } from 'node:test'
import { QueryClient } from '@tanstack/react-query'

import { resetClientState } from '../lib/client-state-reset.ts'
import { defaultAgentCreationDraft, initialWorkbenchView, type AgentCreationSession, type WorkbenchScope } from '../lib/workbench-view-state.ts'
import { bumpChatDraftRevision, clearChatDraft, clearDraftIfRevision, getChatDraft, getDraftSnapshot, resetChatDraftStore, setChatDraft, type ChatDraftScope } from './chat-draft-store.ts'
import { getSubmission, registerSubmissionReset, reserveOrdinarySubmission, resetChatSubmissionStore } from './chat-submission-store.ts'
import { resetShellUiStore, useShellUiStore } from './shell-ui-store.ts'
import {
  applyWorkbenchViewDefault, clearWorkbenchScope, createWorkbenchViewActions,
  discardAgentCreationDraft, getAgentCreationDraft, getWorkbenchView, lastProjectThread,
  resetWorkbenchViewStore, setAgentCreationDraft, subscribeWorkbenchScope, updateWorkbenchView,
  type WorkbenchScopeSnapshot,
} from './workbench-view-store.ts'

const baseScope = {
  userId: 'user-1',
  organizationPublicId: 'org-1',
  projectPublicId: 'project-1',
  sessionHash: 'parent-1',
  conversationId: 'conversation-1',
  surface: 'workbench',
}

const viewScope: WorkbenchScope = {
  userId: baseScope.userId, organizationPublicId: baseScope.organizationPublicId,
  projectPublicId: baseScope.projectPublicId, sessionHash: baseScope.sessionHash,
  chatHash: baseScope.conversationId,
}

const creation = (origin = viewScope): AgentCreationSession => ({
  origin: { ...origin }, open: true, step: 'identity',
  draft: {
    executionOptionId: '', expectedExecutionRevision: '', connectionId: '', harnessId: '', instruction: 'Review the project',
    label: 'Mira', model: '', name: 'mira', provider: '', role: 'worker', variantId: '',
  },
})

beforeEach(() => {
  resetChatSubmissionStore()
  resetChatDraftStore()
  resetShellUiStore()
  resetWorkbenchViewStore()
})

describe('receipt-safe draft revision and actual reset hub', () => {
  it('later typing and clear/retype cannot be cleared by an earlier receipt', () => {
    setChatDraft(baseScope, 'same text')
    const first = getDraftSnapshot(baseScope)
    clearChatDraft(baseScope)
    setChatDraft(baseScope, 'same text')
    const later = getDraftSnapshot(baseScope)
    assert.ok(later.revision > first.revision)
    assert.equal(clearDraftIfRevision(baseScope, first.revision), false)
    assert.equal(getChatDraft(baseScope), 'same text')
    assert.equal(clearDraftIfRevision(baseScope, later.revision), true)
    assert.equal(getChatDraft(baseScope), '')
  })
  it('Plan and recipient changes advance the draft fence without changing text', () => {
    setChatDraft(baseScope, 'plan')
    const before = getDraftSnapshot(baseScope)
    bumpChatDraftRevision(baseScope)
    bumpChatDraftRevision(baseScope)
    assert.ok(getDraftSnapshot(baseScope).revision > before.revision)
    assert.equal(getChatDraft(baseScope), before.text)
    assert.equal(clearDraftIfRevision(baseScope, before.revision), false)
  })
  it('resetClientState disposes hook resources before erasing pending bodies and all existing owners', () => {
    const client = new QueryClient()
    client.setQueryData(['private'], 'value')
    setChatDraft(baseScope, 'private body')
    setAgentCreationDraft(viewScope, creation())
    updateWorkbenchView(viewScope, { mode: 'computer' })
    const id = '00000000-0000-0000-0000-000000000001'
    reserveOrdinarySubmission(viewScope, { text: 'private body', draftRevision: 1 }, 1, () => id)
    let disposed = 0
    const unregister = registerSubmissionReset(() => { disposed++; assert.ok(getSubmission(viewScope, id)) })
    resetClientState(client)
    unregister()
    assert.equal(disposed, 1)
    assert.equal(getSubmission(viewScope, id), null)
    assert.equal(getChatDraft(baseScope), '')
    assert.equal(getAgentCreationDraft(viewScope), null)
    assert.deepEqual(getWorkbenchView(viewScope), initialWorkbenchView())
    assert.equal(client.getQueryCache().getAll().length, 0)
  })
})

describe('chat draft store', () => {
  it('rejects incomplete scope and isolates every ownership dimension', () => {
    const scopes = [
      { ...baseScope, userId: 'user-2' },
      { ...baseScope, organizationPublicId: 'org-2' },
      { ...baseScope, projectPublicId: 'project-2' },
      { ...baseScope, sessionHash: 'parent-2' },
      { ...baseScope, conversationId: 'conversation-2' },
      { ...baseScope, surface: 'another-surface' },
    ]

    setChatDraft(baseScope, 'base')
    scopes.forEach((scope, index) => setChatDraft(scope, `isolated-${index}`))
    setChatDraft({ ...baseScope, userId: '' }, 'invalid')
    setChatDraft({ ...baseScope, organizationPublicId: null }, 'invalid')
    setChatDraft({ ...baseScope, projectPublicId: undefined }, 'invalid')
    setChatDraft({ ...baseScope, sessionHash: null }, 'invalid')
    setChatDraft({ ...baseScope, conversationId: '  ' }, 'invalid')

    assert.equal(getChatDraft(baseScope), 'base')
    scopes.forEach((scope, index) => {
      assert.equal(getChatDraft(scope), `isolated-${index}`)
    })
    assert.equal(getChatDraft({ ...baseScope, userId: '' }), '')
  })

  it('rejects the old incomplete caller shape without guessing a parent session', () => {
    const { sessionHash: _parent, ...legacy } = baseScope
    setChatDraft(legacy as ChatDraftScope, 'legacy text')
    assert.equal(getChatDraft(legacy as ChatDraftScope), '')
    assert.equal(getChatDraft(baseScope), '')
    setChatDraft(baseScope, 'new scoped text')
    clearChatDraft(legacy as ChatDraftScope)
    assert.equal(getChatDraft(baseScope), 'new scoped text')
  })

  it('stores, updates, clears, and resets drafts without persistence', () => {
    const secondScope = { ...baseScope, conversationId: 'conversation-2' }

    setChatDraft(baseScope, 'hello')
    setChatDraft(baseScope, (current) => `${current} world`)
    setChatDraft(secondScope, 'separate')

    assert.equal(getChatDraft(baseScope), 'hello world')
    assert.equal(getChatDraft(secondScope), 'separate')

    clearChatDraft(baseScope)
    assert.equal(getChatDraft(baseScope), '')
    assert.equal(getChatDraft(secondScope), 'separate')

    resetChatDraftStore()
    assert.equal(getChatDraft(secondScope), '')
  })
})

describe('workbench view and creation stores', () => {
  it('copies the paired execution revision defensively and clears it through the real auth reset', () => {
    assert.equal(defaultAgentCreationDraft().expectedExecutionRevision, '')
    const session = creation()
    session.draft.executionOptionId = 'native.openai.codex-default'
    session.draft.expectedExecutionRevision = 'sha256:' + 'a'.repeat(64)
    setAgentCreationDraft(viewScope, session)
    session.draft.expectedExecutionRevision = 'changed caller'
    assert.equal(getAgentCreationDraft(viewScope)?.draft.expectedExecutionRevision, 'sha256:' + 'a'.repeat(64))
    const copy = getAgentCreationDraft(viewScope)!
    copy.draft.expectedExecutionRevision = 'changed reader'
    assert.notEqual(getAgentCreationDraft(viewScope)?.draft.expectedExecutionRevision, 'changed reader')
    resetClientState(new QueryClient())
    assert.equal(getAgentCreationDraft(viewScope), null)
  })
  it('notifies scoped observers with defensive snapshots and stops after unsubscribe', () => {
    const snapshots: WorkbenchScopeSnapshot[] = []
    const unsubscribe = subscribeWorkbenchScope(viewScope, (snapshot) => snapshots.push(snapshot))
    assert.equal(snapshots.length, 1)
    assert.deepEqual(snapshots[0].view, initialWorkbenchView())
    const other = { ...viewScope, chatHash: 'other-child' }
    updateWorkbenchView(other, { destination: 'agents' })
    setAgentCreationDraft(other, creation(other))
    assert.equal(snapshots.length, 1)
    updateWorkbenchView(viewScope, { destination: 'files', pendingResultKeys: ['one'] })
    setAgentCreationDraft(viewScope, creation())
    assert.equal(snapshots.length, 3)
    snapshots[2].view.pendingResultKeys.push('observer-only')
    snapshots[2].creationDraft!.draft.label = 'observer-only'
    assert.deepEqual(getWorkbenchView(viewScope).pendingResultKeys, ['one'])
    assert.equal(getAgentCreationDraft(viewScope)?.draft.label, 'Mira')
    resetWorkbenchViewStore()
    assert.equal(snapshots.length, 4)
    assert.deepEqual(snapshots[3], { view: initialWorkbenchView(), creationDraft: null })
    unsubscribe()
    updateWorkbenchView(viewScope, { destination: 'activity' })
    assert.equal(snapshots.length, 4)
  })

  it('returns only the confirmed thread in this account and project, and drops stale selections', () => {
    const original = createWorkbenchViewActions(viewScope)
    assert.equal(lastProjectThread(viewScope), null)
    original.rememberThread()
    assert.deepEqual(lastProjectThread(viewScope), { sessionHash: viewScope.sessionHash, chatHash: viewScope.chatHash })
    for (const field of ['userId', 'organizationPublicId', 'projectPublicId']) {
      assert.equal(lastProjectThread({ ...viewScope, [field]: 'elsewhere' }), null)
    }
    const next = { ...viewScope, sessionHash: 'newer' }
    const actions = createWorkbenchViewActions(next)
    actions.rememberThread()
    original.forgetThread()
    assert.equal(lastProjectThread(viewScope)?.sessionHash, 'newer')
    actions.forgetThread()
    assert.equal(lastProjectThread(viewScope), null)
    actions.rememberThread()
    clearWorkbenchScope(next)
    actions.rememberThread()
    assert.equal(lastProjectThread(viewScope), null)
    original.rememberThread()
    resetWorkbenchViewStore()
    original.rememberThread()
    assert.equal(lastProjectThread(viewScope), null)
  })

  it('isolates views and creation drafts across every ownership dimension', () => {
    updateWorkbenchView(viewScope, { destination: 'files' })
    setAgentCreationDraft(viewScope, creation())
    for (const field of Object.keys(viewScope) as (keyof WorkbenchScope)[]) {
      const other = { ...viewScope, [field]: 'other' }
      assert.deepEqual(getWorkbenchView(other), initialWorkbenchView())
      assert.equal(getAgentCreationDraft(other), null)
      updateWorkbenchView(other, { destination: 'agents' })
      setAgentCreationDraft(other, { ...creation(other), step: 'binding' })
      assert.equal(getWorkbenchView(viewScope).destination, 'files')
      assert.equal(getAgentCreationDraft(viewScope)?.step, 'identity')
      const incomplete = { ...viewScope, [field]: '' }
      updateWorkbenchView(incomplete, { destination: 'activity' })
      setAgentCreationDraft(incomplete, creation(incomplete))
      assert.deepEqual(getWorkbenchView(incomplete), initialWorkbenchView())
      assert.equal(getAgentCreationDraft(incomplete), null)
    }
  })

  it('allows automatic defaults only before a manual choice for that scope', () => {
    applyWorkbenchViewDefault(viewScope, { destination: 'files' })
    assert.equal(getWorkbenchView(viewScope).destination, 'files')
    updateWorkbenchView(viewScope, { destination: 'none', conversationPercent: 65 })
    applyWorkbenchViewDefault(viewScope, { destination: 'agents', conversationPercent: 50 })
    assert.equal(getWorkbenchView(viewScope).destination, 'none')
    assert.equal(getWorkbenchView(viewScope).conversationPercent, 65)
    clearWorkbenchScope(viewScope)
    applyWorkbenchViewDefault(viewScope, { destination: 'agents' })
    assert.equal(getWorkbenchView(viewScope).destination, 'agents')
  })

  it('preserves chat and creation drafts through mode and room selection changes', () => {
    setChatDraft(baseScope, 'unsent')
    setAgentCreationDraft(viewScope, creation())
    updateWorkbenchView(viewScope, { mode: 'computer' })
    const another = { ...viewScope, chatHash: 'another-child' }
    updateWorkbenchView(another, { destination: 'activity' })
    updateWorkbenchView(viewScope, { mode: 'workspace' })
    assert.equal(getChatDraft(baseScope), 'unsent')
    assert.equal(getAgentCreationDraft(viewScope)?.draft.label, 'Mira')
    assert.equal(getWorkbenchView(viewScope).destination, 'none')
    assert.equal(getWorkbenchView(another).destination, 'activity')
  })

  it('rejects a creation draft whose origin differs from its destination scope', () => {
    const other = { ...viewScope, sessionHash: 'other-parent' }
    setAgentCreationDraft(viewScope, creation(other))
    assert.equal(getAgentCreationDraft(viewScope), null)
    assert.equal(getAgentCreationDraft(other), null)
  })

  it('Cancel and reopen retain the draft while Discard removes only its own draft', () => {
    setAgentCreationDraft(viewScope, creation())
    const other = { ...viewScope, chatHash: 'other-child' }
    setAgentCreationDraft(other, creation(other))
    const draft = getAgentCreationDraft(viewScope)!
    setAgentCreationDraft(viewScope, { ...draft, open: false })
    assert.equal(getAgentCreationDraft(viewScope)?.draft.instruction, 'Review the project')
    assert.equal(getAgentCreationDraft(viewScope)?.open, false)
    setAgentCreationDraft(viewScope, { ...getAgentCreationDraft(viewScope)!, open: true })
    assert.equal(getAgentCreationDraft(viewScope)?.open, true)
    discardAgentCreationDraft(viewScope)
    assert.equal(getAgentCreationDraft(viewScope), null)
    assert.ok(getAgentCreationDraft(other))
  })

  it('late completion remains scoped to its captured origin', () => {
    const scope = { ...viewScope }
    const actions = createWorkbenchViewActions(scope)
    const other = { ...viewScope, chatHash: 'other-child' }
    actions.setCreationDraft(creation())
    setAgentCreationDraft(other, creation(other))
    scope.chatHash = other.chatHash
    actions.discardCreationDraft()
    actions.update({ destination: 'files' })
    assert.equal(getAgentCreationDraft(viewScope), null)
    assert.ok(getAgentCreationDraft(other))
    assert.equal(getWorkbenchView(viewScope).destination, 'files')
    assert.equal(getWorkbenchView(other).destination, 'none')
  })

  it('invalidates delayed actions after scope clear and full reset', () => {
    const old = createWorkbenchViewActions(viewScope)
    clearWorkbenchScope(viewScope)
    const current = createWorkbenchViewActions(viewScope)
    current.setCreationDraft(creation())
    current.update({ destination: 'files' })
    old.update({ destination: 'agents' })
    old.discardCreationDraft()
    assert.equal(getWorkbenchView(viewScope).destination, 'files')
    assert.ok(getAgentCreationDraft(viewScope))
    resetWorkbenchViewStore()
    current.update({ destination: 'activity' })
    current.applyDefault({ destination: 'files' })
    current.setCreationDraft(creation())
    assert.deepEqual(getWorkbenchView(viewScope), initialWorkbenchView())
    assert.equal(getAgentCreationDraft(viewScope), null)
  })

  it('copies owned values instead of retaining caller objects or extra fields', () => {
    const draft = creation()
    Object.assign(draft.draft, { credential: 'must-not-retain' })
    setAgentCreationDraft(viewScope, draft)
    draft.draft.label = 'caller mutation'
    Object.assign(draft.origin, { chatHash: 'caller mutation' })
    const saved = getAgentCreationDraft(viewScope)!
    assert.equal(saved.draft.label, 'Mira')
    assert.equal('credential' in saved.draft, false)
    saved.draft.label = 'reader mutation'
    assert.equal(getAgentCreationDraft(viewScope)?.draft.label, 'Mira')
    updateWorkbenchView(viewScope, { pendingResultKeys: ['one'], ...{ fileContent: 'must-not-retain' } })
    const view = getWorkbenchView(viewScope)
    view.pendingResultKeys.push('reader mutation')
    assert.equal('fileContent' in view, false)
    assert.deepEqual(getWorkbenchView(viewScope).pendingResultKeys, ['one'])
  })

  it('does not read or write browser storage for view, creation or chat drafts', () => {
    const names = ['localStorage', 'sessionStorage'] as const
    const descriptors = names.map((name) => Object.getOwnPropertyDescriptor(globalThis, name))
    try {
      for (const name of names) Object.defineProperty(globalThis, name, {
        configurable: true, get() { throw new Error('browser storage is forbidden') },
      })
      setChatDraft(baseScope, 'unsent')
      updateWorkbenchView(viewScope, { destination: 'files' })
      setAgentCreationDraft(viewScope, creation())
      assert.equal(getChatDraft(baseScope), 'unsent')
      assert.equal(getWorkbenchView(viewScope).destination, 'files')
      assert.ok(getAgentCreationDraft(viewScope))
      resetWorkbenchViewStore()
      resetChatDraftStore()
    } finally {
      names.forEach((name, index) => {
        const descriptor = descriptors[index]
        if (descriptor) Object.defineProperty(globalThis, name, descriptor)
        else Reflect.deleteProperty(globalThis, name)
      })
    }
  })
})

describe('resetClientState auth-loss boundary', () => {
  it('clears actual query, chat, view, creation and shell state and invalidates old callbacks', () => {
    const queryClient = new QueryClient()
    queryClient.setQueryData(['private-room', 'one'], { text: 'old account' })
    const actions = createWorkbenchViewActions(viewScope)
    actions.update({ destination: 'files' })
    actions.setCreationDraft(creation())
    setChatDraft(baseScope, 'unsent')
    useShellUiStore.getState().setRailExpanded(true)
    resetClientState(queryClient)
    assert.equal(queryClient.getQueryCache().getAll().length, 0)
    assert.equal(getChatDraft(baseScope), '')
    assert.deepEqual(getWorkbenchView(viewScope), initialWorkbenchView())
    assert.equal(getAgentCreationDraft(viewScope), null)
    assert.equal(useShellUiStore.getState().railInitialized, false)
    assert.equal(useShellUiStore.getState().railExpanded, false)
    actions.setCreationDraft(creation())
    actions.update({ destination: 'agents' })
    assert.equal(getAgentCreationDraft(viewScope), null)
    assert.deepEqual(getWorkbenchView(viewScope), initialWorkbenchView())
  })
})

describe('useShellUiStore', () => {
  it('initializes once, survives remount initialization, and resets at logout', () => {
    const store = useShellUiStore.getState()
    assert.equal(store.railExpanded, false)
    assert.equal(store.railInitialized, false)

    store.initializeRail(true)
    assert.equal(useShellUiStore.getState().railExpanded, true)

    useShellUiStore.getState().setRailExpanded(false)
    useShellUiStore.getState().initializeRail(true)
    assert.equal(useShellUiStore.getState().railExpanded, false)

    resetShellUiStore()
    assert.equal(useShellUiStore.getState().railExpanded, false)
    assert.equal(useShellUiStore.getState().railInitialized, false)
  })
})
