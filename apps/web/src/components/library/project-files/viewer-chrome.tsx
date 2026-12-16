import type { ReactNode } from 'react'
import { cn } from '@/lib/cn'

/* Adapted from OpenAgents workspace/frontend/components/files/viewer-chrome.tsx
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * P1 keeps the shared footer and toolbar; donor InfoPanel/PendingValue are
 * omitted because P1 has no metadata column.
 * See apps/web/third-party/openagents/project-files/PROVENANCE.md. */

/** The status strip under a viewer. */
export function ViewerFooter({
  left,
  center,
  right,
}: {
  left: ReactNode
  center?: ReactNode
  right?: ReactNode
}) {
  return (
    <footer className="flex h-9 shrink-0 items-center justify-between gap-3 border-t bg-background/50 px-4 text-xs text-muted-foreground backdrop-blur-sm">
      <span className="hidden min-w-0 flex-1 truncate sm:block">{left}</span>
      <span className="min-w-0 flex-1 truncate text-center tabular-nums text-foreground/80">
        {center}
      </span>
      <span className="hidden min-w-0 flex-1 truncate text-right sm:block">{right}</span>
    </footer>
  )
}

/** The strip above a canvas: tools on the left, tools on the right. */
export function ViewerToolbar({
  left,
  right,
  className,
}: {
  left: ReactNode
  right?: ReactNode
  className?: string
}) {
  return (
    <div
      className={cn(
        'flex h-11 shrink-0 items-center justify-between gap-2 border-b px-2',
        className,
      )}
    >
      <div className="flex min-w-0 items-center gap-0.5">{left}</div>
      <div className="flex shrink-0 items-center gap-0.5">{right}</div>
    </div>
  )
}
