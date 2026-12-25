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
      {presentation === 'embedded' ? <span className="min-w-0 flex-1 truncate px-2 text-sm">{activeFeature.label}</span> : <TabsList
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
                <ReservedDockPane label={content.title} source={content.source ?? content.title} />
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
