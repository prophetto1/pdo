import type { CSSProperties, JSX } from "react";
import { useTranslation } from "react-i18next";
import { cn } from "@/lib/cn";
import { formatDateShort } from "@/lib/format";
import type { PackableTask, WeekSegment } from "./month-grid-model";

export type CalendarTask = PackableTask & {
  title: string;
  number: number | null;
  labels?: ReadonlyArray<{
    id: string;
    name: string;
    color: string;
  }>;
};

type CalendarTaskBarProps = {
  segment: WeekSegment<CalendarTask>;
  projectSlug?: string;
  onOpenTask: (taskId: string) => void;
};

/**
 * Relative luminance (WCAG 2.0) so label-painted bars can flip their ink
 * between dark and light text without hardcoding per-swatch pairs.
 */
function isLightColor(color: string): boolean {
  const hex = /^#([0-9A-F]{6})$/i.exec(color.trim());
  if (!hex) return false;
  const value = parseInt(hex[1], 16);
  const channels = [
    (value >> 16) & 0xff,
    (value >> 8) & 0xff,
    value & 0xff,
  ].map((channel) => {
    const normalized = channel / 255;
    return normalized <= 0.03928
      ? normalized / 12.92
      : ((normalized + 0.055) / 1.055) ** 2.4;
  });
  const luminance =
    0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
  return luminance > 0.5;
}

/**
 * Paint from the task's own label color when it carries one — the task record
 * decides its color, the calendar only presents it. Tasks without labels fall
 * back to the style's brand signal so unlabeled work stays scannable.
 */
function labelPaint(labels: CalendarTask["labels"]): {
  style: CSSProperties;
  className: string;
} {
  const color = labels?.[0]?.color;
  const hex =
    color && /^#[0-9A-F]{6}$/i.test(color.trim()) ? color.trim() : null;
  if (!hex) {
    return {
      style: {},
      className:
        "border-primary/60 bg-primary text-primary-foreground hover:border-primary hover:bg-primary/90",
    };
  }
  return {
    style: {
      backgroundColor: hex,
      color: isLightColor(hex) ? "#171717" : "#FAFAFA",
    },
    className:
      "border-transparent hover:brightness-110 focus-visible:brightness-110",
  };
}

export default function CalendarTaskBar({
  segment,
  projectSlug,
  onOpenTask,
}: CalendarTaskBarProps): JSX.Element {
  const { t } = useTranslation();
  const {
    task,
    lane,
    columnStart,
    columnEnd,
    continuesBefore,
    continuesAfter,
  } = segment;

  const taskKey =
    projectSlug && task.number != null
      ? `${projectSlug}-${task.number}`
      : undefined;

  const range = `${formatDateShort(task.scheduleStart)} – ${formatDateShort(
    task.scheduleEnd,
  )}`;

  const paint = labelPaint(task.labels);

  return (
    <button
      type="button"
      style={{
        gridColumn: `${columnStart} / ${columnEnd}`,
        // Row 1 holds the date numbers, so lanes start at row 2.
        gridRow: lane + 2,
        ...paint.style,
      }}
      title={
        taskKey
          ? `${taskKey} · ${task.title} · ${range}`
          : `${task.title} · ${range}`
      }
      aria-label={t("tasks:calendar.taskAriaLabel", {
        title: task.title,
        range,
      })}
      onClick={() => onOpenTask(task.id)}
      className={cn(
        "z-10 mb-0.5 flex h-6 min-w-0 items-center overflow-hidden border px-1.5 text-left text-[11px] font-medium leading-none transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring sm:h-5",
        paint.className,
        // Bars that run past a week edge lose their cap there so the two halves
        // read as one continuous span across rows.
        continuesBefore ? "rounded-l-none border-l-0" : "ml-1 rounded-l-md",
        continuesAfter ? "rounded-r-none border-r-0" : "mr-1 rounded-r-md",
      )}
    >
      <span className="truncate">{task.title}</span>
    </button>
  );
}
