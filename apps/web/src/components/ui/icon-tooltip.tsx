'use client'

import type { ComponentProps, ReactElement } from 'react'

import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip'

/**
 * Canonical hover label for icon chrome (composer, column headers, docks).
 * Uses the shared shadcn Tooltip — never browser `title=` tooltips.
 */
export function IconTooltip({
  children,
  label,
  side = 'bottom',
  sideOffset = 6,
}: {
  children: ReactElement
  label: string
  side?: ComponentProps<typeof TooltipContent>['side']
  sideOffset?: number
}) {
  if (!label.trim()) return children

  return (
    <Tooltip>
      <TooltipTrigger asChild>{children}</TooltipTrigger>
      <TooltipContent side={side} sideOffset={sideOffset}>
        {label}
      </TooltipContent>
    </Tooltip>
  )
}
