import type { ReactNode } from 'react'

import { cn } from '@/lib/cn'

type SheetProps = {
  children: ReactNode
  className?: string
}

/**
 * Product content panel inside AppShell stage — not an overlay.
 * Overlay slide-overs live at `@/components/ui/sheet`. Do not import that from routes.
 */
export function Sheet({ children, className }: SheetProps) {
  /* Borders/radius/shadow are owned by AppShell stage when nested; bare sheet stays neutral. */
  return (
    <section
      className={cn(
        'pdo-sheet flex min-h-0 min-w-0 flex-col overflow-hidden bg-transparent',
        className
      )}
    >
      {children}
    </section>
  )
}
