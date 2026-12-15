// @ts-nocheck
import { Loader2Icon } from "@tasker/icons";
import type React from "react";
import { cn } from "@/lib/cn";

export function Spinner({
  className,
  ...props
}: React.ComponentProps<typeof Loader2Icon>): React.ReactElement {
  return (
    <Loader2Icon
      aria-label="Loading"
      className={cn("animate-spin", className)}
      role="status"
      {...props}
    />
  );
}
