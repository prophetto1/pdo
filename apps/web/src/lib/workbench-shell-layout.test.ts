import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { describe, it } from 'node:test'

import {
  WORKBENCH_SHELL_LAYOUT as layout,
  workbenchChatPanelMinPx,
  workbenchDockMaxPxAtChatMin,
  workbenchSplitSizesFromGroupWidth,
} from './workbench-shell-layout.ts'

describe('on-demand workbench split geometry', () => {
  it('does not charge an on-demand Members view against the conversation floor', () => {
    assert.equal(layout.messageColumnMinPx, 480)
    for (const membersRailPx of [0, 220, 250, 340]) {
      assert.equal(Reflect.apply(workbenchChatPanelMinPx, undefined, [{ ...layout, membersRailPx }]), 480)
    }
    assert.equal(layout.chatPanelMinPx, workbenchChatPanelMinPx())
    assert.equal(layout.chatMinPx, workbenchChatPanelMinPx())
  })

  it('keeps unmeasured defaults complementary without inventing a measured minimum', () => {
    for (const width of [0, -1]) {
      const sizes = workbenchSplitSizesFromGroupWidth(width)
      assert.equal(sizes.chatDefaultSize, 60)
      assert.equal(sizes.chatDefaultSize + sizes.dockDefaultSize, 100)
      assert.equal(sizes.chatMinSize, 0)
      assert.equal(sizes.dockMinSize, 0)
      assert.equal(sizes.dockMaxPx, 0)
    }
  })

  it('reserves a real conversation floor and handle when sizing the work pane', () => {
    assert.equal(workbenchDockMaxPxAtChatMin(0), 0)
    assert.equal(workbenchDockMaxPxAtChatMin(480), 0)
    for (const width of [845, 900, 1200, 1600]) {
      const dock = workbenchDockMaxPxAtChatMin(width)
      assert.equal(dock + workbenchChatPanelMinPx() + layout.splitHandlePx, width)
      assert.ok(dock >= layout.dockMinPx)
    }
  })

  it('returns complementary bounded percentages only for feasible paired widths', () => {
    const threshold = workbenchChatPanelMinPx() + layout.dockMinPx + layout.splitHandlePx
    assert.equal(threshold, 845)
    for (const width of [threshold, threshold + 1, 1024, 1280, 1440, 2000]) {
      const sizes = workbenchSplitSizesFromGroupWidth(width)
      assert.ok(Math.abs(sizes.chatDefaultSize + sizes.dockDefaultSize - 100) < 1e-9)
      assert.ok(sizes.chatDefaultSize >= sizes.chatMinSize)
      assert.ok(sizes.dockDefaultSize >= sizes.dockMinSize)
      assert.ok(sizes.dockDefaultSize <= sizes.dockMaxSize)
      assert.equal(sizes.dockMaxPx, width - 480 - 5)
    }
    // Below the threshold, mounted Workbench owns one focused pane rather
    // than forcing an impossible split from this compatibility adapter.
    assert.ok(workbenchDockMaxPxAtChatMin(threshold - 1) < layout.dockMinPx)
  })

  it('keeps split CSS consistent and retains the intentional independent content caps', () => {
    const css = readFileSync(new URL('../styles.css', import.meta.url), 'utf8')
    const expected = {
      'message-column-min': layout.messageColumnMinPx,
      'chat-min': layout.chatPanelMinPx,
      'chat-default': layout.chatDefaultPx,
      'dock-min': layout.dockMinPx,
      'dock-default': layout.dockDefaultPx,
      'split-handle': layout.splitHandlePx,
      'chrome-header': layout.chromeHeaderPx,
      'content-max': layout.contentMaxPx,
      'composer-max': layout.composerMaxPx,
    }
    for (const [name, value] of Object.entries(expected)) {
      const match = css.match(new RegExp(`--shell-${name}:\\s*(\\d+)px;`))
      assert.equal(Number(match?.[1]), value, `CSS ${name} must match its split contract`)
    }
    assert.equal(layout.contentMaxPx, 950)
    assert.equal(layout.composerMaxPx, 800)
    assert.ok(layout.contentMaxPx > layout.composerMaxPx)
  })
})
