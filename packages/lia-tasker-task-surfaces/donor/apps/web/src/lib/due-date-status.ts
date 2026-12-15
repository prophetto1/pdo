// @ts-nocheck
import { differenceInCalendarDays, startOfDay } from "date-fns";
import { parseTaskCalendarDate } from "@/lib/gantt-dates";

export type DueDateStatus =
  | "overdue"
  | "due-soon"
  | "far-future"
  | "no-due-date";

export function getDueDateStatus(dueDate: string | null): DueDateStatus {
  if (!dueDate) return "no-due-date";

  const due = parseTaskCalendarDate(dueDate);
  if (!due) return "no-due-date";
  const diffInDays = differenceInCalendarDays(due, startOfDay(new Date()));

  if (diffInDays < 0) return "overdue";
  if (diffInDays <= 3) return "due-soon";
  return "far-future";
}

/** Soft tint + chromatic text (not `*-foreground` body/button roles). */
export const dueDateStatusColors = {
  overdue: "bg-destructive/10 text-destructive",
  "due-soon": "bg-warning/10 text-warning",
  "far-future": "bg-muted/50 text-muted-foreground",
  "no-due-date": "bg-muted/50 text-muted-foreground",
} as const;

export const dueDateStatusIcons = {
  overdue: "calendar-x",
  "due-soon": "calendar-clock",
  "far-future": "calendar",
  "no-due-date": "calendar",
} as const;
