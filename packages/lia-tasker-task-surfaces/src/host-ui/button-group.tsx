import * as React from "react"
import { mergeProps } from "@base-ui/react/merge-props"
import { useRender } from "@base-ui/react/use-render"
import { cva, type VariantProps } from "class-variance-authority"

import { cn } from "@/lib/cn"
import { Separator } from "@/components/ui/separator"

/**
 * Platform lock (Jon): every ButtonGroup is **small** — no size prop, no
 * exceptions. Child kit Buttons resolve to `sm` / `icon-sm` via context.
 * Reference: https://ui.shadcn.com/docs/components/base/button-group (Size → Small)
 */
export const BUTTON_GROUP_SIZE = "sm" as const
export const BUTTON_GROUP_ICON_SIZE = "icon-sm" as const

type ButtonGroupContextValue = {
  /** Always sm for product ButtonGroups. */
  size: typeof BUTTON_GROUP_SIZE
  iconSize: typeof BUTTON_GROUP_ICON_SIZE
}

const ButtonGroupContext = React.createContext<ButtonGroupContextValue | null>(
  null
)

/** Read by kit Button to force sm density inside a group. */
export function useButtonGroupSize(): ButtonGroupContextValue | null {
  return React.useContext(ButtonGroupContext)
}

const buttonGroupVariants = cva(
  "flex w-fit items-stretch has-[>[data-slot=button-group]]:gap-2 [&>*]:focus-visible:relative [&>*]:focus-visible:z-10 has-[select[aria-hidden=true]:last-child]:[&>[data-slot=select-trigger]:last-of-type]:rounded-r-md [&>[data-slot=select-trigger]:not([class*='w-'])]:w-fit [&>input]:flex-1",
  {
    variants: {
      orientation: {
        horizontal:
          "[&>*:not(:first-child)]:rounded-l-none [&>*:not(:first-child)]:border-l-0 [&>*:not(:last-child)]:rounded-r-none",
        vertical:
          "flex-col [&>*:not(:first-child)]:rounded-t-none [&>*:not(:first-child)]:border-t-0 [&>*:not(:last-child)]:rounded-b-none",
      },
      appearance: {
        joined: "",
        segmented:
          "inline-grid h-8 grid-flow-col auto-cols-fr gap-0 overflow-hidden rounded-md border border-border bg-background p-0 [&>*]:h-full [&>*]:min-w-[4.75rem] [&>*]:rounded-none [&>*]:border-0 [&>*]:bg-transparent [&>*]:px-3 [&>*]:text-xs [&>*]:font-medium [&>*]:leading-[1.125rem] [&>*]:text-foreground [&>*]:shadow-none [&>*:not(:last-child)]:border-r [&>*:not(:last-child)]:border-border",
      },
    },
    defaultVariants: {
      orientation: "horizontal",
      appearance: "joined",
    },
  }
)

function ButtonGroup({
  className,
  orientation,
  appearance,
  ...props
}: React.ComponentProps<"div"> & VariantProps<typeof buttonGroupVariants>) {
  return (
    <ButtonGroupContext.Provider
      value={{ size: BUTTON_GROUP_SIZE, iconSize: BUTTON_GROUP_ICON_SIZE }}
    >
      <div
        role="group"
        data-slot="button-group"
        data-orientation={orientation}
        data-size={BUTTON_GROUP_SIZE}
        className={cn(
          buttonGroupVariants({ orientation, appearance }),
          className
        )}
        {...props}
      />
    </ButtonGroupContext.Provider>
  )
}

function ButtonGroupText({
  className,
  asChild = false,
  render,
  children,
  ...props
}: React.ComponentProps<"div"> & {
  asChild?: boolean
  render?: useRender.RenderProp
}) {
  const resolved =
    asChild && React.isValidElement(children) ? children : render

  return useRender({
    defaultTagName: "div",
    render: resolved,
    props: mergeProps(
      {
        className: cn(
          // Small group density (matches Button size="sm" height band)
          "flex h-8 items-center gap-1.5 rounded-md border bg-muted px-3 text-sm font-medium shadow-xs [&_svg]:pointer-events-none [&_svg:not([class*='size-'])]:size-4",
          className
        ),
        children: asChild ? undefined : children,
      },
      props
    ),
  })
}

function ButtonGroupSeparator({
  className,
  orientation = "vertical",
  ...props
}: React.ComponentProps<typeof Separator>) {
  return (
    <Separator
      data-slot="button-group-separator"
      orientation={orientation}
      className={cn(
        "relative m-0 self-stretch bg-input data-[orientation=vertical]:h-auto",
        className
      )}
      {...props}
    />
  )
}

export {
  ButtonGroup,
  ButtonGroupSeparator,
  ButtonGroupText,
  buttonGroupVariants,
}
