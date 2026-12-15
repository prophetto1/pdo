"use client"

import * as React from "react"
import { type VariantProps } from "class-variance-authority"
import { Toggle as TogglePrimitive } from "@base-ui/react/toggle"
import { ToggleGroup as ToggleGroupPrimitive } from "@base-ui/react/toggle-group"

import { toggleVariants } from "@/components/ui/toggle"
import { cn } from "@/lib/cn"

const ToggleGroupContext = React.createContext<
  VariantProps<typeof toggleVariants>
>({
  size: "default",
  variant: "default",
})

function ToggleGroup({
  className,
  variant = "default",
  size = "default",
  children,
  type,
  value,
  defaultValue,
  onValueChange,
  ...props
}: Omit<
  React.ComponentProps<typeof ToggleGroupPrimitive>,
  "value" | "defaultValue" | "onValueChange"
> &
  VariantProps<typeof toggleVariants> & {
    /** Radix-compat: Base UI is multi-value; `single` maps to one string. */
    type?: "single" | "multiple"
    value?: string | readonly string[]
    defaultValue?: string | readonly string[]
    onValueChange?: (value: string | string[]) => void
  }) {
  const single = type === "single" || type === undefined
  const normalizedValue =
    value === undefined
      ? undefined
      : Array.isArray(value)
        ? value
        : value
          ? [value]
          : []
  const normalizedDefault =
    defaultValue === undefined
      ? undefined
      : Array.isArray(defaultValue)
        ? defaultValue
        : defaultValue
          ? [defaultValue]
          : []

  return (
    <ToggleGroupPrimitive
      data-slot="toggle-group"
      className={cn(
        "inline-flex w-fit items-center gap-1 rounded-lg bg-muted/50 p-1 text-muted-foreground ring-1 ring-border/50",
        className
      )}
      multiple={!single}
      value={normalizedValue}
      defaultValue={normalizedDefault}
      onValueChange={(groupValue) => {
        if (!onValueChange) return
        if (single) {
          onValueChange(groupValue[0] ?? "")
          return
        }
        onValueChange([...groupValue])
      }}
      {...props}
    >
      <ToggleGroupContext.Provider value={{ size, variant }}>
        {children}
      </ToggleGroupContext.Provider>
    </ToggleGroupPrimitive>
  )
}

function ToggleGroupItem({
  className,
  variant,
  size,
  ...props
}: React.ComponentProps<typeof TogglePrimitive> &
  VariantProps<typeof toggleVariants>) {
  const context = React.useContext(ToggleGroupContext)

  return (
    <TogglePrimitive
      data-slot="toggle-group-item"
      className={cn(
        toggleVariants({
          size: size ?? context.size,
          variant: variant ?? context.variant,
        }),
        "data-pressed:bg-card data-pressed:shadow-xs",
        className
      )}
      {...props}
    />
  )
}

export { ToggleGroup, ToggleGroupItem }
