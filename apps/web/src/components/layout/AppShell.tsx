import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

import {
  AppShellLayoutProvider,
  useAppShellLayoutVariant,
} from '@/components/layout/AppShellLayoutProvider'
import { PdoAppRail } from '@/components/layout/PdoAppRail'
import { PdoPrimaryHeader } from '@/components/layout/PdoPrimaryHeader'
import { RuntimeHeaderProvider } from '@/components/local-runtime/LocalRuntimeHeaderSlot'
import { cn } from '@/lib/cn'
import { useShellUiStore } from '@/stores/shell-ui-store'

type AppShellProps = {
  children: ReactNode
  className?: string
  /** Hide global navigation only for an explicit full-screen surface. */
  hideRail?: boolean
  /** Override the default PDO rail while preserving global-shell geometry. */
  rail?: ReactNode
  /** Select the stage's normal framing contract. */
  stageVariant?: 'framed' | 'workbench-columns'
  headerAction?: ReactNode
  compactThreadsRail?: boolean
}

/** The shared frame encloses both standard pages and workbench columns. */
function AppShellInner({
  children,
  className,
  hideRail = false,
  rail,
  stageVariant = 'framed',
  headerAction,
  compactThreadsRail = false,
}: AppShellProps) {
  const variant = useAppShellLayoutVariant()
  const resolvedRail = hideRail ? null : rail ?? <PdoAppRail />
  const stage = useRef<HTMLDivElement>(null)
  const [actionSlot, setActionSlot] = useState<HTMLElement | null>(null)
  const hasHeader = Boolean(resolvedRail)
  const hasAction = Boolean(headerAction)
  const initializeThreadsRail = useShellUiStore((state) => state.initializeThreadsRail)
  useLayoutEffect(() => {
    if (compactThreadsRail) initializeThreadsRail()
  }, [compactThreadsRail, initializeThreadsRail])
  useLayoutEffect(() => {
    setActionSlot(hasHeader && hasAction
      ? stage.current?.querySelector<HTMLElement>('[data-pdo-content-header] .pdo-primary-actions') ?? null
      : null)
  }, [hasHeader, hasAction])

  return (
    <div
      className="pdo-app-shell flex h-svh min-h-svh min-w-0 w-full flex-row overflow-hidden bg-[var(--shell-canvas)] text-foreground"
      data-shell-layout={variant}
      data-stage-variant={stageVariant}
      data-shell-frame={resolvedRail ? '' : undefined}
    >
      {resolvedRail ? (
        <div
          className="pdo-app-shell-rail-frame flex min-h-0 shrink-0 flex-col"
          data-global-app-rail=""
        >
          {resolvedRail}
        </div>
      ) : null}

      <div ref={stage} className="flex min-h-0 min-w-0 flex-1 flex-col">
        {resolvedRail && <PdoPrimaryHeader />}
        {actionSlot && headerAction && createPortal(headerAction, actionSlot)}
        <div className="pdo-app-shell-stage-wrap flex min-h-0 min-w-0 flex-1 flex-col">
          <div className="pdo-app-shell-stage flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
            <div
              className={cn(
                'pdo-app-shell-main flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden',
                className,
              )}
            >
              {children}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

export function AppShell(props: AppShellProps) {
  return (
    <AppShellLayoutProvider>
      <RuntimeHeaderProvider><AppShellInner {...props} /></RuntimeHeaderProvider>
    </AppShellLayoutProvider>
  )
}
