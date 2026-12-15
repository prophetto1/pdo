import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/cn";
import { getDueDateStatus } from "@/lib/due-date-status";
import { formatDateMedium, formatDateShort, formatDateTime } from "@/lib/format";
import { parseTaskCalendarDate } from "@/lib/gantt-dates";
import type Task from "@/types/task";
import TaskDueDatePopover from "./task-due-date-popover";
import TaskStartDatePopover from "./task-start-date-popover";

type TaskDateLifecycleProps = {
  className?: string;
  task: Task;
};

const cellClassName =
  "flex h-12 min-w-0 w-full flex-col items-start justify-center gap-0.5 rounded-none border-0 px-2.5 py-1.5 text-left shadow-none before:hidden transition-transform active:scale-95 sm:h-12";
const labelClassName =
  "text-[10px] font-medium uppercase leading-none tracking-[0.08em] text-muted-foreground";
const valueClassName =
  "max-w-full truncate text-xs font-semibold leading-none tabular-nums";

function formatTaskCalendarDateShort(value: string): string {
  return formatDateShort(parseTaskCalendarDate(value) ?? value);
}

function formatTaskCalendarDateMedium(value: string): string {
  return formatDateMedium(parseTaskCalendarDate(value) ?? value);
}

export default function TaskDateLifecycle({
  className,
  task,
}: TaskDateLifecycleProps) {
  const { t } = useTranslation();
  const addedLabel = t("tasks:properties.added");
  const startLabel = t("tasks:properties.start");
  const dueLabel = t("tasks:properties.due");
  const noDateLabel = t("tasks:properties.noDate");

  const addedExact = formatDateTime(task.createdAt);
  const startExact = task.startDate
    ? formatTaskCalendarDateMedium(task.startDate)
    : noDateLabel;
  const dueExact = task.dueDate
    ? formatTaskCalendarDateMedium(task.dueDate)
    : noDateLabel;
  const dueStatus = getDueDateStatus(task.dueDate);
  const dueValueColor =
    dueStatus === "overdue"
      ? "text-destructive"
      : dueStatus === "due-soon"
        ? "text-warning"
        : task.dueDate
          ? "text-foreground"
          : "text-muted-foreground";

  return (
    <div
      className={cn(
        "grid w-full basis-full grid-cols-3 overflow-hidden rounded-lg border border-border/60 bg-muted/30",
        className,
      )}
      data-task-date-lifecycle
    >
      <time
        aria-label={`${addedLabel}: ${addedExact}`}
        className="flex h-12 min-w-0 flex-col justify-center gap-0.5 px-2.5 py-1.5"
        data-task-date-cell="added"
        dateTime={task.createdAt}
        title={`${addedLabel}: ${addedExact}`}
      >
        <span className={labelClassName}>{addedLabel}</span>
        <span className={cn(valueClassName, "text-foreground")}>
          {formatDateShort(task.createdAt)}
        </span>
      </time>

      <div className="min-w-0 border-l border-border/60">
        <TaskStartDatePopover task={task}>
          <Button
            aria-label={`${startLabel}: ${startExact}`}
            className={cellClassName}
            data-task-date-cell="start"
            size="sm"
            title={`${startLabel}: ${startExact}`}
            variant="ghost"
          >
            <span className={labelClassName}>{startLabel}</span>
            <span
              className={cn(
                valueClassName,
                task.startDate ? "text-foreground" : "text-muted-foreground",
              )}
            >
              {task.startDate
                ? formatTaskCalendarDateShort(task.startDate)
                : "—"}
            </span>
          </Button>
        </TaskStartDatePopover>
      </div>

      <div className="min-w-0 border-l border-border/60">
        <TaskDueDatePopover task={task}>
          <Button
            aria-label={`${dueLabel}: ${dueExact}`}
            className={cellClassName}
            data-task-date-cell="due"
            size="sm"
            title={`${dueLabel}: ${dueExact}`}
            variant="ghost"
          >
            <span className={labelClassName}>{dueLabel}</span>
            <span className={cn(valueClassName, dueValueColor)}>
              {task.dueDate
                ? formatTaskCalendarDateShort(task.dueDate)
                : "—"}
            </span>
          </Button>
        </TaskDueDatePopover>
      </div>
    </div>
  );
}
