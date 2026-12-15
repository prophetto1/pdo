"use client"

import * as React from "react"
import { mergeProps } from "@base-ui/react/merge-props"
import { useRender } from "@base-ui/react/use-render"

/**
 * Base UI stand-in for Radix `Slot`.
 * Prefer component `asChild`/`render` props where available.
 */
function SlotRoot({
  children,
  ...props
}: React.HTMLAttributes<HTMLElement> & {
  children?: React.ReactNode
}) {
  const child = React.isValidElement(children) ? children : undefined

  return useRender({
    defaultTagName: "span",
    render: child,
    props: mergeProps(
      {
        ...props,
        children: child ? undefined : children,
      },
      {}
    ),
  })
}

export const Slot = {
  Root: SlotRoot,
}

export { SlotRoot }
