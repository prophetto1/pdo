import type { ReactNode } from 'react'

import {
  AppShellLayoutProvider,
  useAppShellLayoutVariant,
} from '@/components/layout/AppShellLayoutProvider'
import { PdoAppRail } from '@/components/layout/PdoAppRail'
import { PdoPrimaryHeader } from '@/components/layout/PdoPrimaryHeader'
import { RuntimeHeaderProvider } from '@/components/local-runtime/LocalRuntimeHeaderSlot'
import { cn } from '@/lib/cn'

type AppShellProps = {
  children: ReactNode
  className?: string
  /** Hide global navigation only for an explicit full-screen surface. */
  hideRail?: boolean
  /** Override the default PDO rail while preserving global-shell geometry. */
  rail?: ReactNode
  /** Select the stage's normal framing contract. */
  stageVariant?: 'framed' | 'workbench-columns'
}

/** The shared frame encloses both standard pages and workbench columns. */
function AppShellInner({
  children,
  className,
  hideRail = false,
  rail,
  stageVariant = 'framed',
}: AppShellProps) {
  const variant = useAppShellLayoutVariant()
  const resolvedRail = hideRail ? null : rail ?? <PdoAppRail />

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

      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        {resolvedRail && <PdoPrimaryHeader />}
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
