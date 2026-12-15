"use client"

import * as React from "react"
import { PreviewCard as HoverCardPrimitive } from "@base-ui/react/preview-card"

import { cn } from "@/lib/cn"

function resolveRender(
  asChild: boolean | undefined,
  children: React.ReactNode,
  render: unknown
): any {
  if (asChild && React.isValidElement(children)) {
    return children
  }
  return render
}

function HoverCard({
  openDelay: _openDelay,
  closeDelay: _closeDelay,
  ...props
}: React.ComponentProps<typeof HoverCardPrimitive.Root> & {
  /** Radix-compat: Preview Card open delay is not configured on Root in Base UI. */
  openDelay?: number
  closeDelay?: number
}) {
  return <HoverCardPrimitive.Root data-slot="hover-card" {...props} />
}

function HoverCardTrigger({
  asChild = false,
  children,
  render,
  ...props
}: Omit<HoverCardPrimitive.Trigger.Props, "render"> & {
  asChild?: boolean
  render?: any
  children?: React.ReactNode
}) {
  return (
    <HoverCardPrimitive.Trigger
      data-slot="hover-card-trigger"
      render={resolveRender(asChild, children, render)}
      {...props}
    >
      {asChild ? undefined : children}
    </HoverCardPrimitive.Trigger>
  )
}

function HoverCardContent({
  className,
  align = "center",
  sideOffset = 4,
  side = "bottom",
  ...props
}: React.ComponentProps<typeof HoverCardPrimitive.Popup> & {
  align?: HoverCardPrimitive.Positioner.Props["align"]
  sideOffset?: HoverCardPrimitive.Positioner.Props["sideOffset"]
  side?: HoverCardPrimitive.Positioner.Props["side"]
}) {
  return (
    <HoverCardPrimitive.Portal data-slot="hover-card-portal">
      <HoverCardPrimitive.Positioner
        align={align}
        side={side}
        sideOffset={sideOffset}
        className="z-50"
        data-slot="hover-card-positioner"
      >
        <HoverCardPrimitive.Popup
          data-slot="hover-card-content"
          className={cn(
            "z-50 w-64 origin-(--transform-origin) rounded-md border bg-popover p-4 text-popover-foreground shadow-md outline-hidden data-[side=bottom]:slide-in-from-top-2 data-[side=left]:slide-in-from-right-2 data-[side=right]:slide-in-from-left-2 data-[side=top]:slide-in-from-bottom-2 data-ending-style:animate-out data-ending-style:fade-out-0 data-ending-style:zoom-out-95 data-starting-style:animate-in data-starting-style:fade-in-0 data-starting-style:zoom-in-95",
            className
          )}
          {...props}
        />
      </HoverCardPrimitive.Positioner>
    </HoverCardPrimitive.Portal>
  )
}

export { HoverCard, HoverCardTrigger, HoverCardContent }
