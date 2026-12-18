import assert from 'node:assert/strict'
import test from 'node:test'
import { THREAD_DOCK_HIDE_TRAVEL_PX, THREAD_DOCK_MIN_PX, THREAD_DOCK_PREVIEW_MIN_PX, threadDockDragState, threadDockGeometry, threadDockLink, threadListBounds } from './thread-work-dock.ts'

test('initial desktop width preserves both splitters and a usable conversation', () => {
  const open = threadDockGeometry(1356, 50, true)
  assert.equal(open.width, 736)
  assert.equal(THREAD_DOCK_MIN_PX, 360)
  assert.equal(THREAD_DOCK_HIDE_TRAVEL_PX, 88)
  assert.equal(THREAD_DOCK_PREVIEW_MIN_PX, 96)
  assert.ok(Math.abs(open.minPercent - 36000 / 1356) < 1e-9)
  assert.equal(threadDockGeometry(1196, 50, true).width, 598)
  assert.equal(open.threadListWidth, 259)
  assert.equal(threadListBounds(1356, 999).width, 440)
  assert.equal(threadListBounds(1356, 10).width, 226)
  assert.equal(threadListBounds(579).width, 0)
  assert.equal(threadDockGeometry(1356, 50, false).width, 678)
})
import { initialWorkbenchView, patchWorkbenchView } from './workbench-view-state.ts'

test('returning to a manual 50% split does not substitute the initial 736px layout', () => {
  const resized = patchWorkbenchView(initialWorkbenchView(), { dockPercent: 50, dockResized: true, threadListWidth: 235 })
  const restored = patchWorkbenchView(resized, { destination: 'projectFiles' })
  assert.equal(threadDockGeometry(1356, restored.dockPercent, !restored.dockResized).width, 678)
  assert.equal(restored.threadListWidth, 235)
  assert.equal(patchWorkbenchView(restored, { threadListWidth: NaN }).threadListWidth, 235)
})

test('drag preview distinguishes a narrow resting width from deliberate dismissal', () => {
  const resting = threadDockDragState(1356, 400)
  assert.equal(resting.previewWidth, 400)
  assert.equal(resting.restingWidth, 400)
  assert.equal(resting.armed, false)
  assert.equal(resting.belowMinimum, false)

  const between = threadDockDragState(1356, 340)
  assert.equal(between.previewWidth, 340)
  assert.equal(between.restingWidth, 360)
  assert.equal(between.armed, false)
  assert.equal(between.belowMinimum, true)

  const threshold = threadDockDragState(1356, 272)
  assert.equal(threshold.previewWidth, 272)
  assert.equal(threshold.restingWidth, 360)
  assert.equal(threshold.armed, true)
  assert.equal(threshold.belowMinimum, true)

  const armed = threadDockDragState(1356, 200)
  assert.equal(armed.previewWidth, 200)
  assert.equal(armed.armed, true)
  const floor = threadDockDragState(1356, 50)
  assert.equal(floor.previewWidth, 96)
  assert.equal(floor.armed, true)
  const cap = threadDockDragState(1356, 2000)
  assert.equal(cap.previewWidth, 949.2)
  assert.equal(cap.restingWidth, 949.2)
  assert.equal(cap.belowMinimum, false)
})

test('the desktop dock uses the framed workspace and the list yields to chat', () => {
  const standard = threadDockGeometry(1356, 50)
  assert.equal(standard.width, 678)
  assert.equal(standard.threadListWidth, 308)
  const wide = threadDockGeometry(1356, 70)
  assert.equal(Math.round(wide.width), 949)
  assert.equal(wide.threadListWidth, 0)
  assert.equal(threadDockGeometry(1196, 50).width, 598)
  assert.equal(threadDockGeometry(580, 50).paired, false)
})

test('hide keeps the last work selection and independent session drafts', () => {
  const fresh = initialWorkbenchView()
  assert.equal(fresh.destination, 'none')
  assert.equal(fresh.lastWorkDestination, 'projectFiles')
  const opened = patchWorkbenchView(fresh, {
    destination: 'canvas', dockPercent: 63, activeCanvasId: 'first',
    canvases: [{ id: 'first', number: 1, notes: 'A draft', x: 15, y: 8 }],
  })
  const hidden = patchWorkbenchView(opened, { destination: 'none' })
  assert.equal(hidden.lastWorkDestination, 'canvas')
  assert.equal(hidden.dockPercent, 63)
  assert.equal(hidden.activeCanvasId, 'first')
  assert.deepEqual(hidden.canvases, opened.canvases)
  assert.notEqual(hidden.canvases[0], opened.canvases[0])
  assert.deepEqual(fresh.canvases, [])
  assert.equal(patchWorkbenchView(hidden, { dockPercent: 85 }).dockPercent, 70)
})

test('only explicit work links in the current scope open the dock', () => {
  const context = {
    origin: 'https://pdo.test',
    filesPath: '/o/org/p/this/project-files',
    browserPath: '/o/org/p/this/session/room/browser',
    chatPath: '/o/org/p/this/session/room/chat/current',
    chatHash: 'current',
    canvasIds: ['mine'],
  }
  assert.deepEqual(threadDockLink(context.filesPath + '?asset=report', context), { kind: 'file', assetId: 'report' })
  assert.deepEqual(threadDockLink(context.browserPath + '?chat=current', context), { kind: 'browser' })
  assert.deepEqual(threadDockLink(context.chatPath + '?canvas=mine', context), { kind: 'canvas', canvasId: 'mine' })
  assert.equal(threadDockLink(context.chatPath + '?canvas=other', context), null)
  assert.equal(threadDockLink(context.browserPath + '?chat=other', context), null)
  assert.equal(threadDockLink('https://other.test' + context.filesPath + '?asset=report', context), null)
  assert.equal(threadDockLink('/o/org/p/other/project-files?asset=report', context), null)
  assert.equal(threadDockLink('javascript:alert(0)', context), null)
})
