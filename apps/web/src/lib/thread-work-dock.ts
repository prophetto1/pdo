export const THREAD_DOCK_DEFAULT_PERCENT = 50
export const THREAD_DOCK_MAX_PERCENT = 70
export const THREAD_DOCK_MIN_PERCENT = 25

const CHAT_MIN_PX = 350
const DOCK_MIN_PX = 360
const THREADS_MIN_PX = 220
const THREADS_PREFERRED_PX = 308
export const THREAD_DOCK_DIVIDER_PX = 5

export function threadDockGeometry(workspaceWidth: number, requestedPercent: number) {
  const paired = workspaceWidth >= CHAT_MIN_PX + DOCK_MIN_PX + THREAD_DOCK_DIVIDER_PX
  if (!paired) {
    return { paired, width: 0, threadListWidth: 0, minPercent: 0, maxPercent: 0, percent: 0 }
  }
  const usable = workspaceWidth - THREAD_DOCK_DIVIDER_PX
  const minWidth = Math.max(DOCK_MIN_PX, workspaceWidth * THREAD_DOCK_MIN_PERCENT / 100)
  const maxWidth = Math.min(usable - CHAT_MIN_PX, workspaceWidth * THREAD_DOCK_MAX_PERCENT / 100)
  const width = Math.min(maxWidth, Math.max(minWidth, workspaceWidth * requestedPercent / 100))
  const listSpace = usable - width - CHAT_MIN_PX
  return {
    paired,
    width,
    threadListWidth: listSpace >= THREADS_MIN_PX ? Math.min(THREADS_PREFERRED_PX, listSpace) : 0,
    minPercent: 100 * minWidth / workspaceWidth,
    maxPercent: 100 * maxWidth / workspaceWidth,
    percent: 100 * width / workspaceWidth,
  }
}

type WorkDockLink =
  | { kind: 'browser' }
  | { kind: 'file'; assetId: string }
  | { kind: 'canvas'; canvasId: string }

export type ThreadDockLinkContext = {
  origin: string
  filesPath: string
  browserPath: string
  chatPath: string
  chatHash: string
  canvasIds: readonly string[]
}

export function threadDockLink(href: string, context: ThreadDockLinkContext): WorkDockLink | null {
  let url: URL
  try {
    url = new URL(href, context.origin)
  } catch {
    return null
  }
  if (url.origin !== context.origin) return null
  const pathname = url.pathname.replace(/\/$/, '')
  if (pathname === context.filesPath) {
    const assetId = url.searchParams.get('asset')?.trim()
    return assetId ? { kind: 'file', assetId } : null
  }
  if (pathname === context.browserPath) {
    const chat = url.searchParams.get('chat')
    return !chat || chat === context.chatHash ? { kind: 'browser' } : null
  }
  if (pathname === context.chatPath) {
    const canvasId = url.searchParams.get('canvas')
    if (canvasId && context.canvasIds.includes(canvasId)) return { kind: 'canvas', canvasId }
  }
  return null
}
