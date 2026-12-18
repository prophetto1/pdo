import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  initialWorkbenchView,
  patchWorkbenchView,
  workbenchViewKey,
  type WorkbenchScope,
} from './workbench-view-state.ts'

const scope: WorkbenchScope = {
  userId: 'viewer', organizationPublicId: 'org', projectPublicId: 'project',
  sessionHash: 'parent', chatHash: 'child',
}

test('every ownership dimension isolates view state and incomplete scopes reject', () => {
  const key = workbenchViewKey(scope)
  assert.ok(key)
  for (const field of Object.keys(scope) as (keyof WorkbenchScope)[]) {
    assert.notEqual(workbenchViewKey({ ...scope, [field]: 'other' }), key)
    for (const missing of ['', '  ', null, undefined]) {
      assert.equal(workbenchViewKey({ ...scope, [field]: missing } as WorkbenchScope), null)
    }
  }
})

test('scope keys preserve exact identifiers without delimiter collisions', () => {
  assert.notEqual(workbenchViewKey({ ...scope, sessionHash: 'a:b', chatHash: 'c' }),
    workbenchViewKey({ ...scope, sessionHash: 'a', chatHash: 'b:c' }))
  assert.notEqual(workbenchViewKey({ ...scope, chatHash: ' child' }), workbenchViewKey(scope))
})

test('fresh views start with chat primary and independent mutable collections', () => {
  const first = initialWorkbenchView()
  const second = initialWorkbenchView()
  assert.deepEqual(first, {
    mode: 'workspace', destination: 'none', conversationPercent: 60, focus: 'conversation',
    selectedResultKey: null, pinnedResultKey: null, followRunId: null,
    pendingResultKeys: [], messageScrollAnchor: null,
    threadListWidth: undefined, dockResized: false,
    lastWorkDestination: 'projectFiles', dockPercent: 50, dockRestorePercent: null,
    projectFileId: null, canvases: [], activeCanvasId: null,
  })
  first.pendingResultKeys.push('first-only')
  assert.deepEqual(second.pendingResultKeys, [])
})

test('patches retain omitted choices, copy arrays, and constrain finite pane widths', () => {
  const chosen = { ...initialWorkbenchView(), selectedResultKey: 'chosen' }
  const pending = ['one']
  const updated = patchWorkbenchView(chosen, { pendingResultKeys: pending, selectedResultKey: undefined })
  pending.push('caller-only')
  assert.equal(updated.selectedResultKey, 'chosen')
  assert.deepEqual(updated.pendingResultKeys, ['one'])
  assert.equal(patchWorkbenchView(chosen, { selectedResultKey: null }).selectedResultKey, null)
  assert.equal(patchWorkbenchView(chosen, { conversationPercent: Number.NaN }).conversationPercent, 60)
  assert.equal(patchWorkbenchView(chosen, { conversationPercent: Infinity }).conversationPercent, 60)
  assert.equal(patchWorkbenchView(chosen, { conversationPercent: -10 }).conversationPercent, 25)
  assert.equal(patchWorkbenchView(chosen, { conversationPercent: 110 }).conversationPercent, 75)
})

test('finite positive narrow dock percentages are accepted and capped at the maximum', () => {
  const fresh = initialWorkbenchView()
  assert.equal(patchWorkbenchView(fresh, { dockPercent: 26.55 }).dockPercent, 26.55)
  assert.equal(patchWorkbenchView(fresh, { dockPercent: 85 }).dockPercent, 70)
  for (const invalid of [0, -1, Number.NaN, Number.POSITIVE_INFINITY]) {
    assert.equal(patchWorkbenchView(fresh, { dockPercent: invalid }).dockPercent, 50)
  }
})
