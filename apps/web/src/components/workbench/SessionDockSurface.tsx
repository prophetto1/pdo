'use client'

import {
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react'
import { IconX } from '@tabler/icons-react'
import { ThreadBrowserPane } from '@/components/workbench/ThreadBrowserPane'

import { Sheet } from '@/components/layout/Sheet'
import { Button } from '@/components/ui/button'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { DockWorkspace } from '@/components/workbench/DockWorkspace'
import { ImageDockPane } from '@/components/workbench/ImageDockPane'
import { cn } from '@/lib/cn'
import {
  SESSION_DOCK_FEATURES,
  dockFeatureForTab,
  type DockTabId,
  type SessionFeatureScope,
} from '@/lib/session-activity-route'

export type SessionDockPresentation = 'embedded' | 'fullscreen' | 'window'

type SessionDockSurfaceProps = {
  activeTab: DockTabId
  /** Far-right dock chrome control (layout toggle). Rendered after expand / window. */
  chromeEnd?: ReactNode
  expandButtonRef?: RefObject<HTMLButtonElement | null>
  onCloseFullscreen?: () => void
  onCloseWindow?: () => void
  onExpand?: () => void
  onOpenWindow?: () => void
  onTabChange: (tab: DockTabId) => void
  presentation: SessionDockPresentation
  scope: SessionFeatureScope
}

const dockTabListClassName = cn(
  'h-7 w-fit min-w-0 flex-1 shrink-0 items-center justify-start gap-0.5 rounded-none bg-transparent p-0',
  'max-w-full overflow-x-auto overflow-y-hidden text-muted-foreground shadow-none',
)

const dockTabTriggerClassName = cn(
  'inline-flex h-auto min-h-0 flex-none shrink-0 grow-0 items-center justify-center gap-0',
  'rounded-md border border-transparent bg-transparent p-[5px]',
  'text-center text-[11px] font-medium leading-none whitespace-nowrap text-muted-foreground shadow-none after:hidden',
  'hover:text-foreground',
  'data-active:border-transparent data-active:bg-muted data-active:text-foreground data-active:shadow-none',
  'dark:data-active:border-transparent dark:data-active:bg-muted dark:data-active:text-foreground',
)

const dockSurfaceContent: Record<DockTabId, {
  path: string
  source?: string
  title: string
}> = {
  browser: { path: 'Native iframe', title: 'Browser' },
  imageViewer: { path: 'Image inventory', source: 'image inventory', title: 'Image Viewer' },
  jsonEditor: { path: 'JSON editor', source: 'JSON editor', title: 'JSON' },
  notes: { path: 'Excalidraw bringover', source: 'Excalidraw', title: 'Notes' },
  reactFlow: { path: 'Flow editor', source: 'React Flow', title: 'React Flow' },
  tasker: { path: 'Kaneo bringover', source: 'Kaneo', title: 'Tasker' },
  terminal: { path: 'Project terminal', source: 'project terminal', title: 'Terminal' },
}

function ExpandDockIcon() {
  return (
    <svg
      aria-hidden="true"
      className="size-5"
      fill="currentColor"
      focusable="false"
      viewBox="0 0 256 256"
    >
      <path d="M200,80v32a8,8,0,0,1-16,0V88H160a8,8,0,0,1,0-16h32A8,8,0,0,1,200,80ZM96,168H72V144a8,8,0,0,0-16,0v32a8,8,0,0,0,8,8H96a8,8,0,0,0,0-16ZM232,56V200a16,16,0,0,1-16,16H40a16,16,0,0,1-16-16V56A16,16,0,0,1,40,40H216A16,16,0,0,1,232,56ZM216,200V56H40V200H216Z" />
    </svg>
  )
}

function OpenDockWindowIcon() {
  return (
    <svg
      aria-hidden="true"
      className="size-5"
      fill="currentColor"
      focusable="false"
      viewBox="0 0 256 256"
    >
      <path d="M208,32H48A16,16,0,0,0,32,48V208a16,16,0,0,0,16,16H208a16,16,0,0,0,16-16V48A16,16,0,0,0,208,32Zm0,176H48V48H208ZM90.34,165.66a8,8,0,0,1,0-11.32L140.69,104H112a8,8,0,0,1,0-16h48a8,8,0,0,1,8,8v48a8,8,0,0,1-16,0V115.31l-50.34,50.35a8,8,0,0,1-11.32,0Z" />
    </svg>
  )
}

function DockTabStrip({
  activeTab,
  chromeEnd,
  expandButtonRef,
  onCloseFullscreen,
  onCloseWindow,
  onExpand,
  onOpenWindow,
  onTabChange,
  presentation,
}: Omit<SessionDockSurfaceProps, 'scope'>) {
  const activeFeature = dockFeatureForTab(activeTab)

  return (
    <>
      {presentation === 'embedded' ? <span className="min-w-0 flex-1 truncate px-2 text-sm">{activeTab === 'browser' ? 'Browser preview' : activeFeature.label}</span> : <TabsList
        aria-label="Workspace panels"
        className={dockTabListClassName}
        variant="default"
      >
        {SESSION_DOCK_FEATURES.map((feature) => (
          <IconTooltip key={feature.tabId} label={feature.label}>
            <TabsTrigger
              className={dockTabTriggerClassName}
              data-dock-tab={feature.tabId}
              value={feature.tabId}
            >
              {feature.label}
            </TabsTrigger>
          </IconTooltip>
        ))}
      </TabsList>}

      {presentation === 'fullscreen' ? (
        <IconTooltip label={`Close ${activeFeature.label} fullscreen`}>
          <Button
            aria-label={`Close ${activeFeature.label} fullscreen`}
            className="ml-1 size-7 shrink-0 active:scale-95"
            onClick={onCloseFullscreen}
            size="icon-xs"
            type="button"
            variant="ghost"
          >
            <IconX aria-hidden="true" className="size-4" />
          </Button>
        </IconTooltip>
      ) : presentation === 'embedded' ? (
        <IconTooltip label={`Expand ${activeFeature.label} to fullscreen`}>
          <Button
            aria-label={`Expand ${activeFeature.label} to fullscreen`}
            className="ml-1 size-7 shrink-0 active:scale-95"
            onClick={onExpand}
            ref={expandButtonRef}
            size="icon-xs"
            type="button"
            variant="ghost"
          >
            <ExpandDockIcon />
          </Button>
        </IconTooltip>
      ) : null}

      {presentation !== 'window' ? (
        <IconTooltip label={`Open ${activeFeature.label} in new window`}>
          <Button
            aria-label={`Open ${activeFeature.label} in new window`}
            className="size-7 shrink-0 active:scale-95"
            onClick={onOpenWindow}
            size="icon-xs"
            type="button"
            variant="ghost"
          >
            <OpenDockWindowIcon />
          </Button>
        </IconTooltip>
      ) : (
        <IconTooltip label="Close dock window">
          <Button
            aria-label="Close dock window"
            className="ml-1 size-7 shrink-0 active:scale-95"
            onClick={onCloseWindow}
            size="icon-xs"
            type="button"
            variant="ghost"
          >
            <IconX aria-hidden="true" className="size-4" />
          </Button>
        </IconTooltip>
      )}
      {chromeEnd ? (
        <div
          className="ml-0.5 flex shrink-0 items-center"
          data-testid="dock-column-layout-toggle"
        >
          {chromeEnd}
        </div>
      ) : null}
    </>
  )
}

function normalizeBrowserAddress(rawAddress: string) {
  const value = rawAddress.trim()
  if (!value) return ''
  if (/^(about|blob|data):/i.test(value)) return value
  if (/^(localhost|127(?:\.\d{1,3}){3})(?::|\/|$)/i.test(value)) {
    return `http://${value}`
  }
  return /^[a-z][a-z\d+.-]*:/i.test(value) ? value : `https://${value}`
}

function BrowserNavIcon({
  className,
  path,
}: {
  className?: string
  path: string
}) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      fill="#FFFFFF"
      height="16"
      viewBox="0 0 256 256"
      width="16"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d={path} />
    </svg>
  )
}

const BROWSER_BACK_ICON_PATH =
  'M228,128a12,12,0,0,1-12,12H69l51.52,51.51a12,12,0,0,1-17,17l-72-72a12,12,0,0,1,0-17l72-72a12,12,0,0,1,17,17L69,116H216A12,12,0,0,1,228,128Z'
const BROWSER_FORWARD_ICON_PATH =
  'M224.49,136.49l-72,72a12,12,0,0,1-17-17L187,140H40a12,12,0,0,1,0-24H187L135.51,64.48a12,12,0,0,1,17-17l72,72A12,12,0,0,1,224.49,136.49Z'
const BROWSER_RELOAD_ICON_PATH =
  'M244,56v48a12,12,0,0,1-12,12H184a12,12,0,1,1,0-24H201.1l-19-17.38c-.13-.12-.26-.24-.38-.37A76,76,0,1,0,127,204h1a75.53,75.53,0,0,0,52.15-20.72,12,12,0,0,1,16.49,17.45A99.45,99.45,0,0,1,128,228h-1.37A100,100,0,1,1,198.51,57.06L220,76.72V56a12,12,0,0,1,24,0Z'

function BrowserPreviewPane() {
  const iframeRef = useRef<HTMLIFrameElement | null>(null)
  const [address, setAddress] = useState('')
  const [browserUrl, setBrowserUrl] = useState('')
  const [reloadKey, setReloadKey] = useState(0)

  const navigateToAddress = useCallback(() => {
    const nextUrl = normalizeBrowserAddress(address)
    if (!nextUrl) return
    setAddress(nextUrl)
    setBrowserUrl(nextUrl)
  }, [address])

  const navigateHistory = useCallback((direction: 'back' | 'forward') => {
    try {
      const history = iframeRef.current?.contentWindow?.history
      if (!history) return
      direction === 'back' ? history.back() : history.forward()
    } catch {
      // Cross-origin frames may block history access. The control remains harmless.
    }
  }, [])

  const reloadBrowser = useCallback(() => {
    try {
      iframeRef.current?.contentWindow?.location.reload()
    } catch {
      setReloadKey((key) => key + 1)
    }
  }, [])

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col bg-background">
      <form
        className="flex shrink-0 items-center gap-1 border-b border-border bg-background px-1.5"
        data-workbench-column-chrome-row=""
        onSubmit={(event) => {
          event.preventDefault()
          navigateToAddress()
        }}
        style={{ height: 'var(--shell-chrome-header, 36px)' }}
      >
        <IconTooltip label="Back">
          <button
            aria-label="Back"
            disabled={!browserUrl}
            className="inline-flex size-7 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-transform hover:bg-muted hover:text-foreground active:scale-95"
            onClick={() => navigateHistory('back')}
            type="button"
          >
            <BrowserNavIcon className="size-4" path={BROWSER_BACK_ICON_PATH} />
          </button>
        </IconTooltip>
        <IconTooltip label="Forward">
          <button
            aria-label="Forward"
            disabled={!browserUrl}
            className="inline-flex size-7 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-transform hover:bg-muted hover:text-foreground active:scale-95"
            onClick={() => navigateHistory('forward')}
            type="button"
          >
            <BrowserNavIcon className="size-4" path={BROWSER_FORWARD_ICON_PATH} />
          </button>
        </IconTooltip>
        <IconTooltip label="Reload">
          <button
            aria-label="Reload"
            disabled={!browserUrl}
            className="inline-flex size-7 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-transform hover:bg-muted hover:text-foreground active:scale-95"
            onClick={reloadBrowser}
            type="button"
          >
            <BrowserNavIcon className="size-4" path={BROWSER_RELOAD_ICON_PATH} />
          </button>
        </IconTooltip>
        <input
          aria-label="Browser URL"
          placeholder="Enter a website address"
          className="h-7 min-w-0 flex-1 rounded-sm border border-border/70 bg-muted/35 px-2 font-mono text-[11px] text-foreground outline-none transition-[border-color,background-color] placeholder:text-muted-foreground/70 focus-visible:border-ring focus-visible:bg-background"
          onChange={(event) => setAddress(event.target.value)}
          spellCheck={false}
          value={address}
        />
      </form>
      {browserUrl ? <iframe
        className="min-h-0 min-w-0 flex-1 bg-background"
        key={`${browserUrl}:${reloadKey}`}
        ref={iframeRef}
        sandbox="allow-downloads allow-forms allow-modals allow-popups allow-presentation allow-same-origin allow-scripts"
        src={browserUrl}
        title="Browser"
      /> : (
        <div className="grid flex-1 place-content-center gap-2 p-6 text-center">
          <h2 className="font-medium">Browser preview</h2>
          <p className="text-sm text-muted-foreground">Enter a website address above and press Enter to open it.</p>
        </div>
      )}
    </div>
  )
}

function ReservedDockPane({ label, source }: { label: string; source: string }) {
  const testId = `reserved-${label.toLowerCase().replace(/[^a-z0-9]+/g, '-')}-dock`
  return (
    <div
      aria-label={`${label} surface reserved for ${source} bringover`}
      className="h-full min-h-0 w-full bg-background"
      data-testid={testId}
    />
  )
}

export function SessionDockSurface(props: SessionDockSurfaceProps) {
  const { activeTab, onTabChange, presentation, scope } = props
  const surfaceRef = useRef<HTMLDivElement | null>(null)
  const content = dockSurfaceContent[activeTab]

  useEffect(() => {
    if (presentation === 'embedded') return
    const frame = window.requestAnimationFrame(() => {
      surfaceRef.current
        ?.querySelector<HTMLElement>(`[data-dock-tab="${activeTab}"]`)
        ?.focus()
    })
    return () => window.cancelAnimationFrame(frame)
  }, [activeTab, presentation])

  return (
    <div
      className="h-full min-h-0 w-full min-w-0 overflow-hidden bg-[var(--vscode-agentsPanel-background)]"
      data-dock-feature={scope.feature}
      data-dock-presentation={presentation}
      data-organization-public-id={scope.organizationPublicId}
      data-project-public-id={scope.projectPublicId}
      data-session-hash={scope.sessionHash}
      ref={surfaceRef}
    >
      <Tabs
        className="content flex h-full min-h-0 flex-col"
        onValueChange={(value) => {
          const feature = SESSION_DOCK_FEATURES.find((candidate) => candidate.tabId === value)
          if (feature) onTabChange(feature.tabId)
        }}
        orientation="horizontal"
        value={activeTab}
      >
        <Sheet className="h-full min-h-0 flex-1">
          {activeTab === 'imageViewer' ? (
            <ImageDockPane
              headerNavigation={<DockTabStrip {...props} />}
              key={`${presentation}:${scope.organizationPublicId}:${scope.projectPublicId}:${scope.sessionHash}`}
              scope={scope}
            />
          ) : (
            <DockWorkspace
              headerClassName="bg-black"
              headerNavigation={<DockTabStrip {...props} />}
              main={
                activeTab === 'browser'
                  ? <ThreadBrowserPane scope={scope}><BrowserPreviewPane /></ThreadBrowserPane>
                  : <ReservedDockPane label={content.title} source={content.source ?? content.title} />
              }
              path={content.path}
              title={content.title}
            />
          )}
        </Sheet>
      </Tabs>
    </div>
  )
}
