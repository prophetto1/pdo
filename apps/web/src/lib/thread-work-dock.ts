export const THREAD_DOCK_DEFAULT_PERCENT = 50
export const THREAD_DOCK_MAX_PERCENT = 70
export const THREAD_DOCK_MIN_PERCENT = 40

// Reserve the chat panel's 1px frame as well as its 350px usable content.
const CHAT_MIN_PX = 351
const DOCK_MIN_PX = 360
export const THREADS_MIN_PX = 226
const THREADS_MAX_PX = 440
const THREADS_DIVIDER_PX = 4
const THREADS_PREFERRED_PX = 308
export const THREAD_DOCK_DIVIDER_PX = 5

export function threadListBounds(space: number, preferred = THREADS_PREFERRED_PX) {
  const max = Math.min(THREADS_MAX_PX, Math.floor(space - THREADS_DIVIDER_PX - CHAT_MIN_PX))
  return {
    min: THREADS_MIN_PX, max,
    width: max < THREADS_MIN_PX ? 0 : Math.max(THREADS_MIN_PX, Math.min(preferred, max)),
  }
}

export function threadDockGeometry(workspaceWidth: number, requestedPercent: number, initial = false) {
  const paired = workspaceWidth >= CHAT_MIN_PX + DOCK_MIN_PX + THREAD_DOCK_DIVIDER_PX
  if (!paired) {
    return { paired, width: 0, threadListWidth: 0, minPercent: 0, maxPercent: 0, percent: 0 }
  }
  const usable = workspaceWidth - THREAD_DOCK_DIVIDER_PX
  const minWidth = Math.max(DOCK_MIN_PX, workspaceWidth * THREAD_DOCK_MIN_PERCENT / 100)
  const maxWidth = Math.min(usable - CHAT_MIN_PX, workspaceWidth * THREAD_DOCK_MAX_PERCENT / 100)
  const preferred = workspaceWidth * requestedPercent / 100
  // At the reviewed desktop size, double the original 368px drawer while
  // retaining space for Threads. Explicit drags, including 50%, always win.
  const opening = initial && requestedPercent === THREAD_DOCK_DEFAULT_PERCENT
    && threadListBounds(usable - 736).width > 0
    ? Math.max(preferred, 736)
    : preferred
  const width = Math.min(maxWidth, Math.max(minWidth, opening))
  return {
    paired,
    width,
    threadListWidth: threadListBounds(usable - width).width,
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
