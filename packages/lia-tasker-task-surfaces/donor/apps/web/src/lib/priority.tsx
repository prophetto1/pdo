// @ts-nocheck
import {
  ChevronDown,
  ChevronsUp,
  ChevronUp,
  CircleAlert,
  Minus,
} from "@tasker/icons";

const REGULAR_PRIORITY_ICON_PROPS = {
  strokeWidth: 1.5,
} as const;

/**
 * Priority icons use chromatic semantic tokens (`text-destructive`,
 * `text-warning`, `text-info`), not `*-foreground`.
 *
 * In Lia, `*-foreground` is body text (or white for solid destructive
 * buttons). Soft status and 12px icons need the hue itself so day/night
 * and Style neutrals stay readable without painting the whole board.
 */
export function getPriorityIcon(priority: string) {
  switch (priority) {
    case "urgent":
      return (
        <CircleAlert
          className="h-[12px] w-[12px] text-destructive"
          strokeWidth={1.5}
        />
      );
    case "high":
      return (
        <ChevronsUp
          className="h-[12px] w-[12px] text-warning"
          {...REGULAR_PRIORITY_ICON_PROPS}
        />
      );
    case "medium":
      return (
        <ChevronUp
          className="h-[12px] w-[12px] text-warning/75"
          {...REGULAR_PRIORITY_ICON_PROPS}
        />
      );
    case "low":
      return (
        <ChevronDown
          className="h-[12px] w-[12px] text-info"
          {...REGULAR_PRIORITY_ICON_PROPS}
        />
      );
    case "no-priority":
      return (
        <Minus
          className="h-[12px] w-[12px] text-muted-foreground"
          {...REGULAR_PRIORITY_ICON_PROPS}
        />
      );
    default:
      return (
        <Minus
          className="h-[12px] w-[12px] text-muted-foreground"
          {...REGULAR_PRIORITY_ICON_PROPS}
        />
      );
  }
}
