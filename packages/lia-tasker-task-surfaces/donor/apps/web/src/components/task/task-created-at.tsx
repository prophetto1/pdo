import { CalendarDays } from "@tasker/icons";
import { useTaskerSurfaceLayout } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { cn } from "@/lib/cn";
import { formatDateMedium, formatDateTime } from "@/lib/format";

type TaskCreatedAtVariant = "card" | "row";

type TaskCreatedAtProps = {
  className?: string;
  createdAt: string;
  variant: TaskCreatedAtVariant;
};

const variantClasses: Record<TaskCreatedAtVariant, string> = {
  card:
    "ml-auto inline-flex shrink-0 items-center gap-1 text-[10px] font-medium tabular-nums text-muted-foreground/75",
  row: "inline-flex shrink-0 items-center gap-1 text-[10px] font-medium tabular-nums text-muted-foreground/75",
};

export default function TaskCreatedAt({
  className,
  createdAt,
  variant,
}: TaskCreatedAtProps) {
  const { t } = useTranslation();
  const compactDock = useTaskerSurfaceLayout() === "dock";

  if (compactDock) return null;

  const addedLabel = t("tasks:properties.added");
  const exactDateTime = formatDateTime(createdAt);
  const visibleDate = formatDateMedium(createdAt);
  const accessibleLabel = `${addedLabel} ${exactDateTime}`;

  return (
    <time
      aria-label={accessibleLabel}
      className={cn(variantClasses[variant], className)}
      data-task-created-at={variant}
      dateTime={createdAt}
      title={accessibleLabel}
    >
      <CalendarDays aria-hidden="true" className="size-3.5 shrink-0" />
      <span className="whitespace-nowrap">
        {addedLabel} {visibleDate}
      </span>
    </time>
  );
}
