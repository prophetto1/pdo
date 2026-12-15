"use client"

import * as React from "react"
import {
  DirectionProvider as BaseDirectionProvider,
  useDirection as useBaseDirection,
} from "@base-ui/react/direction-provider"

function DirectionProvider({
  dir,
  direction,
  children,
}: {
  dir?: "ltr" | "rtl"
  direction?: "ltr" | "rtl"
  children?: React.ReactNode
}) {
  return (
    <BaseDirectionProvider direction={direction ?? dir ?? "ltr"}>
      {children}
    </BaseDirectionProvider>
  )
}

const useDirection = useBaseDirection

export { DirectionProvider, useDirection }
