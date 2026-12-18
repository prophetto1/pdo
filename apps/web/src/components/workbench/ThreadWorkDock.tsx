import { Ellipsis, Plus, X } from 'lucide-react'
import { lazy, Suspense, useEffect, useRef, useState, type PointerEvent, type ReactNode, type RefObject } from 'react'
import { defaultRehypePlugins } from 'streamdown'
import type { MessageResponseProps } from '@/components/ai-elements/message'
import { Button } from '@/components/ui/button'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { Sheet, SheetContent, SheetTitle } from '@/components/ui/sheet'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { threadDockLink, type ThreadDockDragState, type ThreadDockLinkContext, type threadDockGeometry } from '@/lib/thread-work-dock'
import type { ThreadCanvas } from '@/lib/workbench-view-state'

export const THREAD_WORK_DOCK_ID = 'dock'
const Canvas = lazy(() => import('@/components/ai-elements/canvas').then((module) => ({ default: module.Canvas })))

type MarkdownNode = {
  tagName?: string
  properties?: Record<string, unknown>
  children?: MarkdownNode[]
}

export function workDockMarkdown(context: ThreadDockLinkContext): Pick<MessageResponseProps, 'components' | 'rehypePlugins'> {
  function markWorkLinks(node: MarkdownNode) {
    const href = node.properties?.href
    if (node.tagName === 'a' && typeof href === 'string' && threadDockLink(href, context)) {
      node.tagName = 'pdo-work-link'
    }
    node.children?.forEach(markWorkLinks)
  }
  return {
    // Only matching links already processed by the standard sanitizer use the dock renderer.
    rehypePlugins: [
      ...Object.values(defaultRehypePlugins),
      () => (tree: MarkdownNode) => markWorkLinks(tree),
    ],
    components: {
      'pdo-work-link': ({ href, children }: Record<string, unknown>) => (
        typeof href === 'string' && threadDockLink(href, context)
          ? <a className="text-primary underline underline-offset-2" href={href}>{children as ReactNode}</a>
          : <span>{children as ReactNode}</span>
      ),
    },
  }
}

export function ThreadWorkDockDivider({ workspace, geometry, preview, dragContext, onPreview, onCommit, onCancel, onResize, onClose }: {
  workspace: RefObject<HTMLDivElement | null>
  geometry: ReturnType<typeof threadDockGeometry>
  preview: ThreadDockDragState | null
  dragContext: string
  onPreview: (originContext: string, requestedWidth: number) => void
  onCommit: (originContext: string, requestedWidth: number) => void
  onCancel: () => void
  onResize: (percent: number) => void
  onClose: () => void
}) {
  const element = useRef<HTMLDivElement>(null)
  const drag = useRef<{ pointerId: number; pointerOffset: number; originContext: string; moved: boolean; requestedWidth: number } | null>(null)
  const cancelRef = useRef(onCancel)
  cancelRef.current = onCancel
  const [dragging, setDragging] = useState(false)
  const { minPercent, maxPercent, percent } = geometry
  const resize = (next: number) => onResize(Math.max(minPercent, Math.min(maxPercent, next)))
  const releaseCapture = (pointerId: number) => {
    if (element.current?.hasPointerCapture(pointerId)) element.current.releasePointerCapture(pointerId)
  }
  const cancelLocal = (notify = true) => {
    const active = drag.current
    drag.current = null
    setDragging(false)
    if (active) releaseCapture(active.pointerId)
    if (notify) cancelRef.current()
  }
  useEffect(() => () => {
    const active = drag.current
    drag.current = null
    if (active) releaseCapture(active.pointerId)
  }, [])
  const displayPercent = preview ? Math.max(minPercent, Math.min(maxPercent, preview.previewPercent)) : percent
  const displayWidth = preview ? preview.previewWidth : geometry.width
  const valueText = preview
    ? `${Math.round(displayWidth)} pixels${preview.armed ? ', release to hide' : preview.belowMinimum ? ', drag farther to hide' : ''}`
    : `${Math.round(geometry.width)} pixels`

  return (
    <div
      ref={element}
      aria-controls={THREAD_WORK_DOCK_ID}
      aria-label="Resize Work Dock"
      aria-orientation="vertical"
      aria-valuemax={Math.round(maxPercent)}
      aria-valuemin={Math.round(minPercent)}
      aria-valuenow={Math.round(displayPercent)}
      aria-valuetext={valueText}
      className="pdo-pane-divider pdo-thread-dock-divider"
      data-dragging={dragging ? 'true' : undefined}
      role="separator"
      tabIndex={0}
      onKeyDown={(event) => {
        if (drag.current) {
          if (event.key === 'Escape') {
            event.preventDefault()
            event.stopPropagation()
            cancelLocal()
          }
          return
        }
        switch (event.key) {
          case 'ArrowLeft': resize(percent + 2); break
          case 'ArrowRight': resize(percent - 2); break
          case 'Home': resize(minPercent); break
          case 'End': resize(maxPercent); break
          case 'Enter': onClose(); break
          default: return
        }
        event.preventDefault()
      }}
      onLostPointerCapture={(event) => {
        if (drag.current?.pointerId === event.pointerId) cancelLocal()
      }}
      onPointerCancel={(event) => {
        if (drag.current?.pointerId === event.pointerId) cancelLocal()
      }}
      onPointerDown={(event: PointerEvent<HTMLDivElement>) => {
        if (event.button !== 0) return
        event.preventDefault()
        event.currentTarget.focus({ preventScroll: true })
        const rect = event.currentTarget.getBoundingClientRect()
        event.currentTarget.setPointerCapture(event.pointerId)
        drag.current = {
          pointerId: event.pointerId,
          pointerOffset: rect.right - event.clientX,
          originContext: dragContext,
          moved: false,
          requestedWidth: geometry.width,
        }
        setDragging(true)
      }}
      onPointerMove={(event: PointerEvent<HTMLDivElement>) => {
        const active = drag.current
        if (!active || active.pointerId !== event.pointerId) return
        if (active.originContext !== dragContext) {
          cancelLocal()
          return
        }
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return
        const stage = workspace.current?.getBoundingClientRect()
        if (!stage?.width) return
        active.moved = true
        active.requestedWidth = stage.right - event.clientX - active.pointerOffset
        onPreview(active.originContext, active.requestedWidth)
      }}
      onPointerUp={(event: PointerEvent<HTMLDivElement>) => {
        const active = drag.current
        if (!active || active.pointerId !== event.pointerId) return
        const { originContext, moved, requestedWidth } = active
        drag.current = null
        setDragging(false)
        releaseCapture(event.pointerId)
        if (originContext !== dragContext) {
          cancelRef.current()
          return
        }
        if (moved) onCommit(originContext, requestedWidth)
      }}>
      <span aria-hidden="true" className="pdo-pane-divider-hit" />
    </div>
  )
}

export function ThreadWorkDock({
  activeTab, activeCanvas, tabs, drawer, width, canWiden, widened, buttonRef, dragCue,
  onSelect, onAddCanvas, onCloseCanvas, onClose, onWiden, onFullscreen, onOpenWindow, dockOptionsRef, children,
}: {
  activeTab: string
  activeCanvas?: ThreadCanvas
  tabs: Array<{ id: string; label: string }>
  drawer: boolean
  width: number
  canWiden: boolean
  widened: boolean
  buttonRef: RefObject<HTMLButtonElement | null>
  dragCue?: string | null
  onSelect: (id: string) => void
  onAddCanvas: () => void
  onCloseCanvas: (id: string) => void
  onClose: () => void
  onWiden: () => void
  onFullscreen?: () => void
  onOpenWindow?: () => void
  dockOptionsRef: RefObject<HTMLButtonElement | null>
  children: ReactNode
}) {
  const pane = (
    <Tabs value={activeTab} onValueChange={onSelect} className="h-full min-h-0 min-w-0 gap-0">
      <header className="pdo-thread-dock-header" data-workbench-column-chrome-row="">
        <TabsList aria-label="Work Dock tabs" className="h-full min-w-0 flex-1 justify-start overflow-x-auto bg-transparent p-1" variant="line">
          {tabs.map(({ id, label }) => (
            <TabsTrigger key={id} value={id} className="h-7 flex-none rounded-sm px-2 text-xs after:hidden">
              {label}
            </TabsTrigger>
          ))}
        </TabsList>
        <div className="flex shrink-0 items-center gap-0.5 pr-1">
          {activeCanvas && (
            <IconTooltip label={`Close Canvas ${activeCanvas.number}`}>
              <Button aria-label={`Close Canvas ${activeCanvas.number}`} size="icon-sm" type="button" variant="ghost"
                onClick={() => onCloseCanvas(activeCanvas.id)}>
                <X aria-hidden="true" />
              </Button>
            </IconTooltip>
          )}
          <IconTooltip label="New canvas">
            <Button aria-label="New canvas" size="icon-sm" type="button" variant="ghost" onClick={onAddCanvas}>
              <Plus aria-hidden="true" />
            </Button>
          </IconTooltip>
          <DropdownMenu>
            <IconTooltip label="Work Dock options">
              <DropdownMenuTrigger asChild>
                <Button aria-label="Work Dock options" ref={dockOptionsRef} size="icon-sm" type="button" variant="ghost">
                  <Ellipsis aria-hidden="true" />
                </Button>
              </DropdownMenuTrigger>
            </IconTooltip>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => onSelect('files')}>Working folder</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => onSelect('image')}>Images</DropdownMenuItem>
              {!drawer && (widened || canWiden) && <>
                <DropdownMenuSeparator />
                <DropdownMenuItem onSelect={onWiden}>{widened ? 'Restore panel width' : 'Widen panel'}</DropdownMenuItem>
              </>}
              {(onFullscreen || onOpenWindow) && <DropdownMenuSeparator />}
              {onFullscreen && <DropdownMenuItem onSelect={onFullscreen}>Full screen</DropdownMenuItem>}
              {onOpenWindow && <DropdownMenuItem onSelect={onOpenWindow}>Open in window</DropdownMenuItem>}
            </DropdownMenuContent>
          </DropdownMenu>
          {drawer && (
            <IconTooltip label="Close side panel">
              <Button aria-label="Close side panel" size="icon-sm" type="button" variant="ghost" onClick={onClose}>
                <X aria-hidden="true" />
              </Button>
            </IconTooltip>
          )}
        </div>
      </header>
      <TabsContent value={activeTab} className="pdo-thread-dock-content flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        {children}
      </TabsContent>
    </Tabs>
  )

  if (drawer) return (
    <Sheet open onOpenChange={(open) => { if (!open) onClose() }}>
      <SheetContent id={THREAD_WORK_DOCK_ID} className="w-full max-w-[34rem] gap-0 sm:max-w-[34rem]"
        side="right" showCloseButton={false} finalFocus={buttonRef}>
        <SheetTitle className="sr-only">Work Dock</SheetTitle>
        {pane}
      </SheetContent>
    </Sheet>
  )

  return (
    <aside id={THREAD_WORK_DOCK_ID} aria-label="Work Dock"
      className="pdo-workbench-dock relative flex h-full min-h-0 min-w-0 shrink-0 flex-col overflow-hidden bg-background"
      style={{ width }}>
      {pane}
      {dragCue && <div className="pdo-thread-dock-release" role="status" aria-live="polite">{dragCue}</div>}
    </aside>
  )
}

export function ThreadWorkCanvas({ canvas, onChange }: {
  canvas: ThreadCanvas
  onChange: (patch: Partial<Pick<ThreadCanvas, 'notes' | 'x' | 'y'>>) => void
}) {
  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col">
      <div className="min-h-40 flex-1">
        <Suspense fallback={<p role="status" className="p-3 text-sm">Opening canvas…</p>}>
          <Canvas
            aria-label={`Canvas ${canvas.number}`}
            deleteKeyCode={null}
            nodes={[{
              id: canvas.id,
              position: { x: canvas.x, y: canvas.y },
              data: { label: <span className="whitespace-pre-wrap break-words">{canvas.notes.trim() || 'Note'}</span> },
            }]}
            onNodesChange={(changes) => {
              for (const change of changes) {
                if (change.type === 'position' && change.position) onChange(change.position)
              }
            }}
          />
        </Suspense>
      </div>
      <label className="flex shrink-0 flex-col gap-1 border-t border-border p-3 text-xs font-medium">
        Notes
        <textarea
          className="min-h-20 resize-y rounded-md border border-border bg-background p-2 text-sm font-normal focus-visible:outline-ring"
          value={canvas.notes}
          onChange={(event) => onChange({ notes: event.currentTarget.value })}
        />
      </label>
    </div>
  )
}
