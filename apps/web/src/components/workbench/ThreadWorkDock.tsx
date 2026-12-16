import { Ellipsis, Maximize2, Minimize2, PanelRightClose, Plus, X } from 'lucide-react'
import { lazy, Suspense, useRef, type ReactNode, type RefObject } from 'react'
import { defaultRehypePlugins } from 'streamdown'
import type { MessageResponseProps } from '@/components/ai-elements/message'
import { Button } from '@/components/ui/button'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { Sheet, SheetContent, SheetTitle } from '@/components/ui/sheet'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { THREAD_DOCK_MAX_PERCENT, threadDockLink, type ThreadDockLinkContext, type threadDockGeometry } from '@/lib/thread-work-dock'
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

export function ThreadWorkDockDivider({ workspace, geometry, onResize, onClose }: {
  workspace: RefObject<HTMLDivElement | null>
  geometry: ReturnType<typeof threadDockGeometry>
  onResize: (percent: number) => void
  onClose: () => void
}) {
  const pointerOffset = useRef(0)
  const { minPercent, maxPercent, percent } = geometry
  const resize = (next: number) => onResize(Math.max(minPercent, Math.min(maxPercent, next)))

  return (
    <div
      aria-controls={THREAD_WORK_DOCK_ID}
      aria-label="Resize Work Dock"
      aria-orientation="vertical"
      aria-valuemax={Math.round(maxPercent)}
      aria-valuemin={Math.round(minPercent)}
      aria-valuenow={Math.round(percent)}
      className="pdo-thread-dock-divider"
      role="separator"
      tabIndex={0}
      onKeyDown={(event) => {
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
      onPointerDown={(event) => {
        if (event.button !== 0) return
        pointerOffset.current = event.currentTarget.getBoundingClientRect().right - event.clientX
        event.currentTarget.setPointerCapture(event.pointerId)
      }}
      onPointerMove={(event) => {
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return
        const stage = workspace.current?.getBoundingClientRect()
        if (stage?.width) resize(100 * (stage.right - event.clientX - pointerOffset.current) / stage.width)
      }}
    />
  )
}

export function ThreadWorkDock({
  activeTab, activeCanvas, tabs, drawer, width, canWiden, widened, buttonRef,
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
            <Button aria-label={`Close Canvas ${activeCanvas.number}`} size="icon-sm" type="button" variant="ghost"
              onClick={() => onCloseCanvas(activeCanvas.id)}>
              <X aria-hidden="true" />
            </Button>
          )}
          <Button aria-label="New canvas" title="New canvas" size="icon-sm" type="button" variant="ghost" onClick={onAddCanvas}>
            <Plus aria-hidden="true" />
          </Button>
          {!drawer && canWiden && (
            <Button aria-label={widened ? 'Restore Work Dock width' : 'Widen Work Dock'}
              title={widened ? 'Restore Work Dock width' : `Widen Work Dock to ${THREAD_DOCK_MAX_PERCENT}%`}
              size="icon-sm" type="button" variant="ghost" onClick={onWiden}>
              {widened ? <Minimize2 aria-hidden="true" /> : <Maximize2 aria-hidden="true" />}
            </Button>
          )}
          {onFullscreen && onOpenWindow && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button aria-label="Work Dock view options" ref={dockOptionsRef} size="icon-sm" type="button" variant="ghost">
                  <Ellipsis aria-hidden="true" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onSelect={onFullscreen}>Full screen</DropdownMenuItem>
                <DropdownMenuItem onSelect={onOpenWindow}>Open separate window</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          )}
          <Button aria-label="Close Work Dock" title="Close Work Dock" size="icon-sm" type="button" variant="ghost" onClick={onClose}>
            <PanelRightClose aria-hidden="true" />
          </Button>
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
      className="pdo-workbench-dock flex h-full min-h-0 min-w-0 shrink-0 flex-col overflow-hidden bg-background"
      style={{ width }}>
      {pane}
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
