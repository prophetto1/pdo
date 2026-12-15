// @ts-nocheck
import { addDays, differenceInCalendarDays, startOfDay } from "date-fns";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useUpdateTask } from "@/hooks/mutations/task/use-update-task";
import { cn } from "@/lib/cn";
import {
  getBarGridColumns,
  indexInDays,
  toCalendarDayString,
} from "@/lib/gantt-dates";
import { toast } from "@/lib/toast";
import type Task from "@/types/task";

const CLICK_MOVE_THRESHOLD_PX = 4;
const MOBILE_MOVE_THRESHOLD_PX = 14;

type ScheduledTask = Task & {
  scheduleStart: Date;
  scheduleEnd: Date;
};

type GanttTaskBarProps = {
  task: ScheduledTask;
  timeline: {
    days: Date[];
    rangeStart: Date;
    gridTemplateColumns: string;
  };
  pixelsPerDay: number;
  isMobile?: boolean;
  /** Selected = inspector open; bar is the home for title. */
  selected?: boolean;
  /**
   * Extra grid columns before day 1. Always 0 when the # rail is a fixed
   * sibling outside the Gantt (preferred). Kept only for legacy same-grid layouts.
   */
  railOffsetColumns?: number;
  onOpenTask: () => void;
};

const toIsoDay = toCalendarDayString;

/** Solid fills only — translucent bars stack into mud when rows/header overlap. */
function ganttBarTone(status: string | null | undefined): {
  bar: string;
  edge: string;
} {
  const key = (status ?? "").toLowerCase();
  if (key === "done" || key.includes("done") || key.includes("complete")) {
    return {
      bar: "border-emerald-700/30 bg-emerald-100 text-emerald-950 hover:border-emerald-700/50 dark:border-emerald-400/35 dark:bg-emerald-950 dark:text-emerald-50",
      edge: "bg-emerald-600 dark:bg-emerald-400",
    };
  }
  if (key === "in-progress" || key.includes("progress")) {
    return {
      bar: "border-sky-700/30 bg-sky-100 text-sky-950 hover:border-sky-700/50 dark:border-sky-400/35 dark:bg-sky-950 dark:text-sky-50",
      edge: "bg-sky-600 dark:bg-sky-400",
    };
  }
  if (key === "in-review" || key.includes("review")) {
    return {
      bar: "border-violet-700/30 bg-violet-100 text-violet-950 hover:border-violet-700/50 dark:border-violet-400/35 dark:bg-violet-950 dark:text-violet-50",
      edge: "bg-violet-600 dark:bg-violet-400",
    };
  }
  // To Do — warm amber (was falling through to muted gray)
  if (
    key === "to-do" ||
    key === "todo" ||
    key.includes("to-do") ||
    key.includes("todo")
  ) {
    return {
      bar: "border-amber-700/35 bg-amber-100 text-amber-950 hover:border-amber-700/55 dark:border-amber-400/40 dark:bg-amber-950 dark:text-amber-50",
      edge: "bg-amber-600 dark:bg-amber-400",
    };
  }
  if (key === "planned" || key.includes("plan") || key.includes("backlog")) {
    return {
      bar: "border-rose-700/30 bg-rose-100 text-rose-950 hover:border-rose-700/50 dark:border-rose-400/35 dark:bg-rose-950 dark:text-rose-50",
      edge: "bg-rose-600 dark:bg-rose-400",
    };
  }
  // Last resort: still colorful, not gray muted
  return {
    bar: "border-indigo-700/30 bg-indigo-100 text-indigo-950 hover:border-indigo-700/50 dark:border-indigo-400/35 dark:bg-indigo-950 dark:text-indigo-50",
    edge: "bg-indigo-600 dark:bg-indigo-400",
  };
}

export function GanttTaskBar({
  task,
  timeline,
  pixelsPerDay,
  isMobile = false,
  selected = false,
  railOffsetColumns = 0,
  onOpenTask,
}: GanttTaskBarProps) {
  const { t } = useTranslation();
  const { mutateAsync: updateTask } = useUpdateTask({
    refreshProjectTasks: true,
  });
  const [dragDisplay, setDragDisplay] = useState<{
    start: Date;
    end: Date;
  } | null>(null);

  // Drop the drag overlay once server data matches
  useEffect(() => {
    if (!dragDisplay) return;
    const startMatches =
      differenceInCalendarDays(task.scheduleStart, dragDisplay.start) === 0;
    const endMatches =
      differenceInCalendarDays(task.scheduleEnd, dragDisplay.end) === 0;
    if (startMatches && endMatches) {
      setDragDisplay(null);
    }
  }, [dragDisplay, task.scheduleEnd, task.scheduleStart]);

  const displayStart = dragDisplay?.start ?? task.scheduleStart;
  const displayEnd = dragDisplay?.end ?? task.scheduleEnd;

  const trackCount = timeline.days.length;
  const placed = getBarGridColumns(displayStart, displayEnd, timeline.days);
  const barInView = placed.barInView;
  // Shift day lines past the optional # rail column on the parent row grid.
  const lineStart = placed.lineStart + railOffsetColumns;
  const lineEnd = placed.lineEnd + railOffsetColumns;

  const persistDates = useCallback(
    async (nextStart: Date, nextEnd: Date): Promise<boolean> => {
      try {
        await updateTask({
          ...task,
          startDate: toIsoDay(nextStart),
          dueDate: toIsoDay(nextEnd),
        });
        return true;
      } catch (error) {
        toast.error(
          error instanceof Error
            ? error.message
            : t("tasks:gantt.updateDatesError"),
        );
        return false;
      }
    },
    [task, updateTask, t],
  );

  const pxPerDay = Math.max(pixelsPerDay, 1e-6);
  const moveThresholdPx = isMobile
    ? MOBILE_MOVE_THRESHOLD_PX
    : CLICK_MOVE_THRESHOLD_PX;

  const handleResizeLeftPointerDown = (event: React.PointerEvent) => {
    event.preventDefault();
    event.stopPropagation();
    const originX = event.clientX;
    const initialStart = task.scheduleStart;
    const initialEnd = task.scheduleEnd;
    const startIdx = indexInDays(initialStart, timeline.days);
    const endIdx = indexInDays(initialEnd, timeline.days);

    const onMove = (ev: PointerEvent) => {
      const deltaDays = Math.round((ev.clientX - originX) / pxPerDay);
      let nextStartIdx = startIdx + deltaDays;
      nextStartIdx = Math.max(0, Math.min(nextStartIdx, endIdx));
      const nextStart = timeline.days[nextStartIdx] ?? initialStart;
      const nextEnd = initialEnd;
      setDragDisplay({ start: nextStart, end: nextEnd });
    };

    const onUp = async (ev: PointerEvent) => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
      if (ev.type === "pointercancel") {
        setDragDisplay(null);
        return;
      }
      const deltaDays = Math.round((ev.clientX - originX) / pxPerDay);
      let nextStartIdx = startIdx + deltaDays;
      nextStartIdx = Math.max(0, Math.min(nextStartIdx, endIdx));
      const nextStart = timeline.days[nextStartIdx] ?? initialStart;
      if (nextStart.getTime() === initialStart.getTime()) {
        setDragDisplay(null);
        return;
      }
      const ok = await persistDates(nextStart, initialEnd);
      if (!ok) {
        setDragDisplay(null);
      }
    };

    const onCancel = onUp;

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
  };

  const handleResizeRightPointerDown = (event: React.PointerEvent) => {
    event.preventDefault();
    event.stopPropagation();
    const originX = event.clientX;
    const initialStart = task.scheduleStart;
    const initialEnd = task.scheduleEnd;
    const startIdx = indexInDays(initialStart, timeline.days);
    const endIdx = indexInDays(initialEnd, timeline.days);

    const onMove = (ev: PointerEvent) => {
      const deltaDays = Math.round((ev.clientX - originX) / pxPerDay);
      let nextEndIdx = endIdx + deltaDays;
      nextEndIdx = Math.max(startIdx, Math.min(nextEndIdx, trackCount - 1));
      const nextEnd = timeline.days[nextEndIdx] ?? initialEnd;
      const nextStart = initialStart;
      setDragDisplay({ start: nextStart, end: nextEnd });
    };

    const onUp = async (ev: PointerEvent) => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
      if (ev.type === "pointercancel") {
        setDragDisplay(null);
        return;
      }
      const deltaDays = Math.round((ev.clientX - originX) / pxPerDay);
      let nextEndIdx = endIdx + deltaDays;
      nextEndIdx = Math.max(startIdx, Math.min(nextEndIdx, trackCount - 1));
      const nextEnd = timeline.days[nextEndIdx] ?? initialEnd;
      if (nextEnd.getTime() === initialEnd.getTime()) {
        setDragDisplay(null);
        return;
      }
      const ok = await persistDates(initialStart, nextEnd);
      if (!ok) {
        setDragDisplay(null);
      }
    };

    const onCancel = onUp;

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
  };

  const handleMovePointerDown = (event: React.PointerEvent) => {
    if (event.button !== 0) return;
    event.preventDefault();
    const originX = event.clientX;
    const initialStart = task.scheduleStart;
    const initialEnd = task.scheduleEnd;
    const durationDays = differenceInCalendarDays(
      startOfDay(initialEnd),
      startOfDay(initialStart),
    );
    const startIdx = indexInDays(initialStart, timeline.days);

    const onMove = (ev: PointerEvent) => {
      const deltaDays = Math.round((ev.clientX - originX) / pxPerDay);
      let nextStartIdx = startIdx + deltaDays;
      const maxStart = trackCount - 1 - durationDays;
      nextStartIdx = Math.max(0, Math.min(nextStartIdx, maxStart));
      const nextStart = timeline.days[nextStartIdx] ?? initialStart;
      const nextEnd = addDays(nextStart, durationDays);
      setDragDisplay({ start: nextStart, end: nextEnd });
    };

    const onUp = async (ev: PointerEvent) => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
      if (ev.type === "pointercancel") {
        setDragDisplay(null);
        return;
      }
      const moved = Math.abs(ev.clientX - originX);
      const deltaDays = Math.round((ev.clientX - originX) / pxPerDay);
      let nextStartIdx = startIdx + deltaDays;
      const maxStart = trackCount - 1 - durationDays;
      nextStartIdx = Math.max(0, Math.min(nextStartIdx, maxStart));
      const nextStart = timeline.days[nextStartIdx] ?? initialStart;
      const nextEnd = addDays(nextStart, durationDays);

      if (moved < moveThresholdPx) {
        setDragDisplay(null);
        onOpenTask();
        return;
      }
      if (
        nextStart.getTime() === initialStart.getTime() &&
        nextEnd.getTime() === initialEnd.getTime()
      ) {
        setDragDisplay(null);
        return;
      }
      const ok = await persistDates(nextStart, nextEnd);
      if (!ok) {
        setDragDisplay(null);
      }
    };

    const onCancel = onUp;

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
  };

  if (!barInView || lineEnd <= lineStart) {
    return null;
  }

  // # lives in the fixed left rail. Title lives on the bar; full detail is the
  // floating inspector.
  const spanDays = Math.max(1, lineEnd - lineStart);
  const showBarTitle = spanDays >= 2 || selected;
  const tone = ganttBarTone(task.status);

  // Direct grid child of the day-only row grid. Fixed row height + overflow on
  // the row prevents bars from painting into neighbors. Solid fills only.
  return (
    <div
      style={{ gridColumn: `${lineStart} / ${lineEnd}` }}
      className={cn(
        "group relative z-[1] mx-0.5 my-1.5 flex h-8 min-w-0 items-stretch self-center overflow-hidden rounded-md border text-left shadow-sm transition-[border-color,box-shadow] sm:h-7",
        tone.bar,
        selected &&
          "z-[2] ring-2 ring-primary ring-offset-1 ring-offset-background",
        "hover:z-[2] hover:shadow-md",
      )}
      title={`#${task.number ?? "?"} · ${task.title} · ${toIsoDay(displayStart)} → ${toIsoDay(displayEnd)}`}
      data-task-number={task.number ?? undefined}
      data-schedule-start={toIsoDay(displayStart)}
      data-schedule-end={toIsoDay(displayEnd)}
    >
      <span
        aria-hidden
        className={cn("absolute inset-y-0 left-0 w-0.5", tone.edge)}
      />
      <button
        type="button"
        aria-label={t("tasks:gantt.resizeStart")}
        onPointerDown={handleResizeLeftPointerDown}
        className={cn(
          "relative z-20 w-1.5 shrink-0 cursor-ew-resize touch-none border-r border-black/10 hover:bg-black/10 dark:border-white/15 dark:hover:bg-white/10",
          isMobile && "w-2.5",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1",
        )}
      />
      <button
        type="button"
        aria-label={t("tasks:gantt.taskAriaLabel", { title: task.title })}
        className="relative z-10 min-w-0 flex-1 cursor-grab touch-manipulation overflow-hidden px-1.5 text-left active:cursor-grabbing"
        onPointerDown={handleMovePointerDown}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onOpenTask();
          }
        }}
      >
        {showBarTitle ? (
          <span className="relative z-10 min-w-0 truncate text-[11px] font-medium leading-none">
            {task.title}
          </span>
        ) : (
          <span className="sr-only">{task.title}</span>
        )}
      </button>
      <button
        type="button"
        aria-label={t("tasks:gantt.resizeDue")}
        onPointerDown={handleResizeRightPointerDown}
        className={cn(
          "relative z-20 w-1.5 shrink-0 cursor-ew-resize touch-none border-l border-black/10 hover:bg-black/10 dark:border-white/15 dark:hover:bg-white/10",
          isMobile && "w-2.5",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1",
        )}
      />
    </div>
  );
}
