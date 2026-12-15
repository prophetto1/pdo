"use client"

import * as React from "react"
import { Collapsible as CollapsiblePrimitive } from "@base-ui/react/collapsible"

type AsChildCompat = {
  asChild?: boolean
  render?: React.ReactElement | ((props: any, state: any) => React.ReactElement)
}

type CollapsibleProps = React.ComponentProps<"div"> &
  AsChildCompat & {
    defaultOpen?: boolean
    disabled?: boolean
    onOpenChange?: (open: boolean) => void
    open?: boolean
  }

type CollapsibleTriggerProps = React.ComponentProps<"button"> &
  AsChildCompat & {
    nativeButton?: boolean
  }

type CollapsibleContentProps = React.ComponentProps<"div"> &
  AsChildCompat & {
    keepMounted?: boolean
  }

function resolveRender(
  asChild: boolean | undefined,
  children: React.ReactNode,
  render: AsChildCompat["render"]
): CollapsiblePrimitive.Root.Props["render"] {
  if (asChild && React.isValidElement(children)) {
    return children as CollapsiblePrimitive.Root.Props["render"]
  }
  return render as CollapsiblePrimitive.Root.Props["render"]
}

function Collapsible({
  asChild = false,
  children,
  render,
  ...props
}: CollapsibleProps) {
  return (
    <CollapsiblePrimitive.Root
      data-slot="collapsible"
      render={resolveRender(asChild, children, render)}
      {...(props as CollapsiblePrimitive.Root.Props)}
    >
      {asChild ? undefined : children}
    </CollapsiblePrimitive.Root>
  )
}

function CollapsibleTrigger({
  asChild = false,
  children,
  render,
  ...props
}: CollapsibleTriggerProps) {
  return (
    <CollapsiblePrimitive.Trigger
      data-slot="collapsible-trigger"
      render={resolveRender(asChild, children, render)}
      {...(props as CollapsiblePrimitive.Trigger.Props)}
    >
      {asChild ? undefined : children}
    </CollapsiblePrimitive.Trigger>
  )
}

function CollapsibleContent({
  asChild = false,
  children,
  render,
  className,
  ...props
}: CollapsibleContentProps) {
  return (
    <CollapsiblePrimitive.Panel
      data-slot="collapsible-content"
      className={className}
      render={resolveRender(asChild, children, render)}
      {...(props as CollapsiblePrimitive.Panel.Props)}
    >
      {asChild ? undefined : children}
    </CollapsiblePrimitive.Panel>
  )
}

export { Collapsible, CollapsibleTrigger, CollapsibleContent }
