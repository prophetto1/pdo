/**
 * Current chat/work split contract (mirrored in styles.css :root).
 * Members open on demand. Legacy rail constants do not add to the chat floor.
 * Centered messages and composer retain separate 950px/800px caps.
 */
export const WORKBENCH_SHELL_LAYOUT = {
  railExpandedPx: 248,
  railCompactPx: 52,
  dockTabRailPx: 40,
  shellGapPx: 0,
  splitHandlePx: 5,
  /** Shared 36px band for the conversation tabs and adjacent Work header. */
  chromeHeaderPx: 36,
  /** Legacy rail dimensions; not a permanent conversation column. */
  membersRailPx: 250,
  membersRailMinPx: 220,
  membersRailMaxPx: 340,
  /** Readable conversation floor, independent of on-demand Members. */
  messageColumnMinPx: 480,
  /** Chat ResizablePanel floor. */
  chatPanelMinPx: 480,
  /** @deprecated Use chatPanelMinPx; kept as alias so older call sites mean the panel floor. */
  chatMinPx: 480,
  /** Default conversation panel. Paired with dockDefaultPx as one split. */
  chatDefaultPx: 720,
  dockMinPx: 360,
  /** Default adjacent Work panel. */
  dockDefaultPx: 480,
  /** Session message column cap — VS AGENTS_CENTERED_CONTENT_MAX_WIDTH. */
  contentMaxPx: 950,
  /** VS Agents input cap copied from sessions/contrib/chat/browser/media/chatInput.css. */
  composerMaxPx: 800,
} as const

export type WorkbenchSplitSizes = {
  groupWidthPx: number
  chatDefaultSize: number
  chatMinSize: number
  chatPanelMinPx: number
  dockDefaultSize: number
  dockMinSize: number
  dockMinPx: number
  /** Max dock width (px) complementary to left panel min; 0 when group unmeasured. */
  dockMaxPx: number
  dockMaxSize: number
}

function pxToGroupPercent(px: number, groupWidthPx: number): number {
  if (groupWidthPx <= 0) {
    return 0
  }

  return (px / groupWidthPx) * 100
}

/** Chat panel hard minimum; members no longer consume a permanent column. */
export function workbenchChatPanelMinPx(
  layout = WORKBENCH_SHELL_LAYOUT
): number {
  return layout.messageColumnMinPx
}

/** Max dock width (px) when the left panel is at its hard minimum. */
export function workbenchDockMaxPxAtChatMin(
  groupWidthPx: number,
  layout = WORKBENCH_SHELL_LAYOUT
): number {
  if (groupWidthPx <= 0) {
    return 0
  }

  const leftMin = workbenchChatPanelMinPx(layout)
  return Math.max(0, groupWidthPx - leftMin - layout.splitHandlePx)
}

/** Convert shell pixel limits into percent sizes for adapters that still need %. */
export function workbenchSplitSizesFromGroupWidth(
  groupWidthPx: number,
  layout = WORKBENCH_SHELL_LAYOUT
): WorkbenchSplitSizes {
  const chatPanelMinPx = workbenchChatPanelMinPx(layout)
  const dockMinPx = layout.dockMinPx
  const dockMaxPx = workbenchDockMaxPxAtChatMin(groupWidthPx, layout)

  if (groupWidthPx <= 0) {
    const chatDefaultSize =
      (layout.chatDefaultPx / (layout.chatDefaultPx + layout.dockDefaultPx)) * 100
    return {
      groupWidthPx: 0,
      chatDefaultSize,
      chatMinSize: 0,
      chatPanelMinPx,
      dockDefaultSize: 100 - chatDefaultSize,
      dockMinSize: 0,
      dockMinPx,
      dockMaxPx: 0,
      dockMaxSize: 0,
    }
  }

  const chatMinSize = Math.min(pxToGroupPercent(chatPanelMinPx, groupWidthPx), 100)
  const dockMinSize = Math.min(pxToGroupPercent(dockMinPx, groupWidthPx), 100)
  const dockMaxSize = Math.min(pxToGroupPercent(dockMaxPx, groupWidthPx), 100)
  const chatDefaultSize = Math.min(
    Math.max(60, chatMinSize),
    100 - dockMinSize
  )
  const dockDefaultSize = Math.min(
    Math.max(40, dockMinSize),
    Math.min(100 - chatMinSize, dockMaxSize || 100 - chatMinSize)
  )

  return {
    groupWidthPx,
    chatDefaultSize,
    chatMinSize,
    chatPanelMinPx,
    dockDefaultSize,
    dockMinSize,
    dockMinPx,
    dockMaxPx,
    dockMaxSize,
  }
}

/** Chat panel minSize as % for a given split-group width (legacy percent adapter). */
export function workbenchChatMinSizePercent(
  groupWidthPx: number,
  layout = WORKBENCH_SHELL_LAYOUT
): number {
  return workbenchSplitSizesFromGroupWidth(groupWidthPx, layout).chatMinSize
}
