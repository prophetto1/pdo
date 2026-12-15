import { parseTaskCalendarDate } from "@/lib/gantt-dates";
import type { TaskerReadTask as Task } from "../../adapters/tasker-read-model";

export type SortField =
  "position" | "createdAt" | "priority" | "dueDate" | "title" | "number";

export type SortDirection = "asc" | "desc";

export type SortConfig = {
  field: SortField;
  direction: SortDirection;
};

const priorityOrder: Record<string, number> = {
  urgent: 4,
  high: 3,
  medium: 2,
  low: 1,
};

function getPriorityValue(priority: string | null): number {
  if (!priority) return 0;
  return priorityOrder[priority] ?? 0;
}

export function sortTasks<TTask extends Task>(
  tasks: ReadonlyArray<TTask>,
  config: SortConfig,
): TTask[] {
  if (config.field === "position") {
    return [...tasks];
  }

  const sorted = [...tasks].sort((a, b) => {
    let comparison = 0;

    switch (config.field) {
      case "priority": {
        comparison =
          getPriorityValue(a.priority) - getPriorityValue(b.priority);
        break;
      }
      case "dueDate": {
        const aDate = parseTaskCalendarDate(a.dueDate);
        const bDate = parseTaskCalendarDate(b.dueDate);
        if (!aDate && !bDate) comparison = 0;
        else if (!aDate) comparison = 1;
        else if (!bDate) comparison = -1;
        else comparison = aDate.getTime() - bDate.getTime();
        break;
      }
      case "createdAt": {
        comparison =
          new Date(a.createdAt).getTime() - new Date(b.createdAt).getTime();
        break;
      }
      case "title": {
        comparison = a.title.localeCompare(b.title);
        break;
      }
      case "number": {
        comparison = (a.number ?? 0) - (b.number ?? 0);
        break;
      }
    }

    return config.direction === "asc" ? comparison : -comparison;
  });

  return sorted;
}
