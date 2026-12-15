"use client"

import * as React from "react"

import { cn } from "@/lib/cn"

/**
 * Pure CSS aspect-ratio primitive (no Radix).
 * Keeps the previous shadcn `ratio` prop API.
 */
function AspectRatio({
  className,
  ratio = 1,
  style,
  ...props
}: React.ComponentProps<"div"> & {
  ratio?: number
}) {
  return (
    <div
      data-slot="aspect-ratio"
      className={cn("relative w-full", className)}
      style={{
        aspectRatio: String(ratio),
        ...style,
      }}
      {...props}
    />
  )
}

export { AspectRatio }
