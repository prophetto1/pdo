'use client'

import type { ComponentType, ReactNode } from 'react'
import { IconLayoutSidebarRight, IconX } from '@tabler/icons-react'

import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
} from '@/components/ui/resizable'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Button } from '@/components/ui/button'
import { IconTooltip } from '@/components/ui/icon-tooltip'
import { cn } from '@/lib/cn'
import { typographyStyle } from '@/lib/design-system'

type DockWorkspaceProps = {
  title: string
  path?: string
  icon?: ComponentType<{ size?: number | string; stroke?: number; className?: string }>
  headerNavigation?: ReactNode
  sidebarLabel?: string
  sidebar?: ReactNode
  main: ReactNode
  onClose?: () => void
  closeLabel?: string
  sidebarClassName?: string
  sidebarDefaultSize?: string
  sidebarMinSize?: string
  scrollSidebar?: boolean
  showSidebarLabel?: boolean
  showHeader?: boolean
  showHeaderTitle?: boolean
  className?: string
  /** Extra classes for the first-row header (tabs strip). */
  headerClassName?: string
}

export function DockWorkspace({
  title,
  headerNavigation,
  icon: Icon = IconLayoutSidebarRight,
  sidebarLabel = 'Files',
  sidebar,
  main,
  onClose,
  closeLabel = 'Close dock',
  sidebarClassName,
  sidebarDefaultSize = '32%',
  sidebarMinSize = '22%',
  scrollSidebar = true,
  showSidebarLabel = true,
  showHeader = true,
  showHeaderTitle = true,
  className,
  headerClassName,
}: DockWorkspaceProps) {
  return (
    <section
      className={cn(
        'pane-body flex h-full min-h-0 w-full min-w-0 flex-col overflow-hidden bg-[var(--vscode-agentsPanel-background)] text-[var(--vscode-agentsPanel-foreground)]',
        className
      )}
      data-agents-dock-workspace=""
    >
      {showHeader ? (
        <header
          className={cn(
            'title flex shrink-0 items-center gap-1 overflow-hidden border-b border-border bg-transparent px-2',
            headerClassName,
          )}
          data-workbench-column-chrome-row=""
          style={{ height: 'var(--shell-chrome-header, 36px)' }}
        >
          {headerNavigation ? (
            <div className="flex h-full min-w-0 flex-1 items-center">{headerNavigation}</div>
          ) : showHeaderTitle ? (
            <div className="flex min-w-0 flex-1 items-center gap-1 text-muted-foreground">
              <Icon className="size-3.5 shrink-0 opacity-80" />
              <div
                className="min-w-0 truncate leading-none text-foreground"
                style={typographyStyle('ui.label')}
              >
                {title}
              </div>
            </div>
          ) : (
            <div className="min-w-0 flex-1" />
          )}
          {onClose ? (
            <IconTooltip label={closeLabel}>
              <Button
                aria-label={closeLabel}
                className="size-6 shrink-0 active:scale-95"
                onClick={onClose}
                size="icon-xs"
                type="button"
                variant="ghost"
              >
                <IconX className="size-3.5" />
              </Button>
            </IconTooltip>
          ) : null}
        </header>
      ) : null}

      {sidebar ? (
        <ResizablePanelGroup direction="horizontal" className="min-h-0 flex-1">
          <ResizablePanel
            id={`${title}-workspace-sidebar`}
            order={1}
            className={cn('min-h-0 min-w-0 bg-transparent', sidebarClassName)}
            defaultSize={sidebarDefaultSize}
            minSize={sidebarMinSize}
          >
            <div className="flex h-full min-h-0 flex-col">
              {showSidebarLabel ? (
                <div
                  className="flex h-6 shrink-0 items-center px-2 text-muted-foreground"
                  style={typographyStyle('ui.overline')}
                >
                  {sidebarLabel}
                </div>
              ) : null}
              {scrollSidebar ? (
                <ScrollArea className="min-h-0 flex-1">{sidebar}</ScrollArea>
              ) : (
                <div className="min-h-0 min-w-0 flex-1 overflow-hidden">{sidebar}</div>
              )}
            </div>
          </ResizablePanel>

          <ResizableHandle className="w-px overflow-x-hidden bg-border/40 after:bg-transparent" />

          <ResizablePanel
            id={`${title}-workspace-main`}
            order={2}
            className="min-h-0 min-w-0 bg-transparent"
            defaultSize="68%"
            minSize="42%"
          >
            <div className="h-full min-h-0 w-full overflow-hidden">{main}</div>
          </ResizablePanel>
        </ResizablePanelGroup>
      ) : (
        <div className="min-h-0 flex-1 overflow-hidden bg-transparent">{main}</div>
      )}
    </section>
  )
}
