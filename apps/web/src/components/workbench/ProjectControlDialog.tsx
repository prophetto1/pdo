import type { ReactNode } from 'react'

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { cn } from '@/lib/cn'

export function ProjectControlDialog({
  children,
  description,
  onOpenChange,
  open,
  size = 'wide',
  testId,
  title,
}: {
  children: ReactNode
  description: string
  onOpenChange: (open: boolean) => void
  open: boolean
  size?: 'form' | 'wide'
  testId: string
  title: string
}) {
  return (
    <Dialog onOpenChange={onOpenChange} open={open}>
      <DialogContent
        className={cn(
          'gap-0 overflow-hidden overscroll-contain p-0',
          size === 'form'
            ? 'grid h-[calc(100dvh-1rem)] max-h-[calc(100dvh-1rem)] w-[calc(100vw-1rem)] max-w-[520px] grid-rows-[auto_minmax(0,1fr)] sm:h-auto sm:max-h-[calc(100dvh-2rem)] sm:w-[calc(100vw-2rem)] sm:max-w-[520px]'
            // Must override DialogContent's default `sm:max-w-lg` or the shell stays narrow.
            : 'grid h-[min(900px,calc(100dvh-2rem))] w-[calc(100vw-2rem)] max-w-[calc(100vw-2rem)] grid-rows-[auto_minmax(0,1fr)] sm:max-w-[min(1440px,calc(100vw-2rem))]',
        )}
        data-testid={testId}
      >
        <DialogHeader
          className={cn(
            'shrink-0 space-y-0.5 border-b border-border text-left',
            size === 'form' ? 'px-5 py-3' : 'h-10 justify-center px-3 pr-12',
          )}
        >
          <DialogTitle
            className={cn(
              size === 'form'
                ? 'text-sm font-semibold text-foreground'
                : 'text-xs font-normal text-muted-foreground',
            )}
          >
            {title}
          </DialogTitle>
          <DialogDescription
            className={cn(
              size === 'form'
                ? 'text-xs text-muted-foreground'
                : 'sr-only',
            )}
          >
            {description}
          </DialogDescription>
        </DialogHeader>
        <div className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-background">
          {children}
        </div>
      </DialogContent>
    </Dialog>
  )
}
