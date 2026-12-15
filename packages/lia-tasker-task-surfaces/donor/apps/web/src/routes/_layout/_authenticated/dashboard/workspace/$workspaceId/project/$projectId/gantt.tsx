// @ts-nocheck
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import {
  format,
  isSameMonth,
  isSameYear,
  isToday,
} from "date-fns";
import { ChevronLeft, ChevronRight, Search, X } from "@tasker/icons";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import ProjectLayout from "@/components/common/project-layout";
import { GanttTaskBar } from "@/components/gantt/gantt-task-bar";
import PageTitle from "@/components/page-title";
import TaskDescription from "@/components/task/task-description";
import TaskTitle from "@/components/task/task-title";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import useGetTask from "@/hooks/queries/task/use-get-task";
import { useGetTasks } from "@/hooks/queries/task/use-get-tasks";
import { useIsMobile } from "@/hooks/use-mobile";
import { cn } from "@/lib/cn";
import {
  buildGanttWeeklyCalendar,
  normalizeScheduleRange,
  parseTaskCalendarDate,
  toCalendarDayString,
} from "@/lib/gantt-dates";
import { useUserPreferencesStore } from "@/store/user-preferences";

type GanttSearchParams = {
  taskId?: string;
};

export const Route = createFileRoute(
  "/_layout/_authenticated/dashboard/workspace/$workspaceId/project/$projectId/gantt",
)({
  component: RouteComponent,
  validateSearch: (search: Record<string, unknown>): GanttSearchParams => ({
    taskId: typeof search.taskId === "string" ? search.taskId : undefined,
  }),
});

function ganttStatusDotClass(status: string | null | undefined): string {
  const key = (status ?? "").toLowerCase();
  if (key === "done" || key.includes("done") || key.includes("complete")) {
    return "bg-emerald-500";
  }
  if (key === "in-progress" || key.includes("progress")) {
    return "bg-sky-500";
  }
  if (key === "in-review" || key.includes("review")) {
    return "bg-violet-500";
  }
  if (key === "planned" || key.includes("plan") || key.includes("backlog")) {
    return "bg-amber-500";
  }
  return "bg-muted-foreground/50";
}

function formatGanttWeekRange(start: Date, end: Date): string {
  if (!isSameYear(start, end)) {
    return `${format(start, "MMM d, yyyy")}–${format(end, "MMM d, yyyy")}`;
  }
  if (!isSameMonth(start, end)) {
    return `${format(start, "MMM d")}–${format(end, "MMM d")}`;
  }
  return `${format(start, "MMM d")}–${format(end, "d")}`;
}

const GANTT_LEADING_CONTEXT_WEEKS = 3;

/**
 * Inline Gantt task body — sits flush right of the # rail when a row is open.
 * Not a floating/draggable panel; the day grid starts after this column.
 */
function GanttInlineTaskDetail({
  taskId,
  projectId,
  workspaceId,
  scheduleStart,
  scheduleEnd,
  onClose,
}: {
  taskId: string;
  projectId: string;
  workspaceId: string;
  scheduleStart?: Date;
  scheduleEnd?: Date;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { data: task, isLoading } = useGetTask(taskId);

  return (
    <div
      className="flex h-full min-h-0 flex-col gap-2 overflow-y-auto bg-background px-2.5 py-2"
      data-tasker-gantt-inline-detail=""
    >
      <div className="flex items-start justify-between gap-1">
        <div className="min-w-0 flex-1">
          {isLoading || !task ? (
            <div className="h-4 w-3/4 animate-pulse rounded bg-muted" />
          ) : (
            <TaskTitle taskId={taskId} />
          )}
        </div>
        <Button
          type="button"
          variant="ghost"
          size="xs"
          className="size-7 shrink-0 p-0"
          aria-label={t("common:close", { defaultValue: "Close" })}
          onClick={onClose}
        >
          <X className="size-3.5" />
        </Button>
      </div>
      {scheduleStart && scheduleEnd ? (
        <p className="font-mono text-[10px] tabular-nums text-muted-foreground">
          {toCalendarDayString(scheduleStart)} → {toCalendarDayString(scheduleEnd)}
        </p>
      ) : null}
      {task?.status ? (
        <p className="text-[11px] text-muted-foreground">
          <span className="font-medium text-foreground/80">
            {t("tasks:fields.status", { defaultValue: "Status" })}:
          </span>{" "}
          {task.status}
        </p>
      ) : null}
      <div className="min-h-0 flex-1 text-[12px] leading-snug">
        <TaskDescription taskId={taskId} />
      </div>
      <p className="sr-only">
        {workspaceId}/{projectId}/{taskId}
      </p>
    </div>
  );
}

function RouteComponent() {
  const { t } = useTranslation();
  const { projectId, workspaceId } = Route.useParams();
  const { taskId } = Route.useSearch();
  const navigate = useNavigate();
  const { data: project } = useGetTasks(projectId);
  const weekStartsOn = useUserPreferencesStore((state) => state.weekStartsOn);
  const isMobile = useIsMobile();
  const [isTaskRailOpen, setIsTaskRailOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");

  // Week buckets stay readable while their seven day tracks retain exact bar dates.
  // ~10% tighter than 1.75/1.5 so weekly columns pack better on demo / laptop widths.
  const dayColumnWidthRem = isMobile ? 1.575 : 1.35;
  // Narrow sticky # rail (number only). ONE scroller for the whole chart
  // (scrollbar on the right) — no separate left scroller.
  const taskColumnWidthRem = isMobile ? 4.25 : 4.75;
  // ~10cm detail column flush right of # when a row is selected (pushes dates right).
  const detailColumnWidthRem = isMobile ? 14 : 22;
  const showTaskRail = !isMobile || isTaskRailOpen;
  const railWidthRem = showTaskRail ? taskColumnWidthRem : 0;
  const detailOpen = Boolean(taskId);
  const detailWidthRem = detailOpen ? detailColumnWidthRem : 0;
  const leftChromeRem = railWidthRem + detailWidthRem;
  const timelineTrackRef = useRef<HTMLDivElement>(null);
  const chartScrollRef = useRef<HTMLDivElement>(null);
  const [pixelsPerDay, setPixelsPerDay] = useState(44);

  const selectTask = (id: string | undefined) => {
    navigate({
      to: ".",
      search: id ? { taskId: id } : {},
      replace: true,
    });
  };

  useEffect(() => {
    if (!isMobile) {
      setIsTaskRailOpen(true);
      return;
    }

    setIsTaskRailOpen(false);
  }, [isMobile]);

  const allTasks = useMemo(
    () => [
      ...(project?.columns.flatMap((column) => column.tasks) ?? []),
      ...(project?.plannedTasks ?? []),
    ],
    [project],
  );

  const parsedTasks = useMemo(() => {
    return allTasks
      .map((task) => {
        const parsedStart =
          parseTaskCalendarDate(task.startDate) ??
          parseTaskCalendarDate(task.dueDate);
        const parsedEnd =
          parseTaskCalendarDate(task.dueDate) ??
          parseTaskCalendarDate(task.startDate);

        if (!parsedStart || !parsedEnd) return null;

        const { start, end } = normalizeScheduleRange(parsedStart, parsedEnd);

        return {
          ...task,
          scheduleStart: start,
          scheduleEnd: end,
        };
      })
      .filter((task): task is NonNullable<typeof task> => task !== null)
      .sort(
        (left, right) =>
          left.scheduleStart.getTime() - right.scheduleStart.getTime(),
      );
  }, [allTasks]);

  const scheduledTasks = useMemo(() => {
    const normalizedQuery = searchQuery.trim().toLowerCase();
    if (!normalizedQuery) return parsedTasks;

    return parsedTasks.filter((task) => {
      return (
        task.title.toLowerCase().includes(normalizedQuery) ||
        `${project?.slug ?? ""}-${task.number ?? ""}`
          .toLowerCase()
          .includes(normalizedQuery) ||
        task.status.toLowerCase().includes(normalizedQuery)
      );
    });
  }, [parsedTasks, project?.slug, searchQuery]);
  const selectedScheduled = useMemo(
    () => scheduledTasks.find((task) => task.id === taskId),
    [scheduledTasks, taskId],
  );

  const timeline = useMemo(() => {
    if (parsedTasks.length === 0) return null;

    const earliest = parsedTasks.reduce(
      (current, task) =>
        task.scheduleStart < current ? task.scheduleStart : current,
      parsedTasks[0].scheduleStart,
    );
    const latest = parsedTasks.reduce(
      (current, task) =>
        task.scheduleEnd > current ? task.scheduleEnd : current,
      parsedTasks[0].scheduleEnd,
    );

    const calendar = buildGanttWeeklyCalendar({
      earliest,
      latest,
      weekStartsOn,
    });
    const { days } = calendar;

    const dayTrackTemplate = `repeat(${days.length}, minmax(${dayColumnWidthRem}rem, ${dayColumnWidthRem}rem))`;

    return {
      ...calendar,
      earliest,
      gridTemplateColumns: dayTrackTemplate,
      timelineMinWidthRem: days.length * dayColumnWidthRem,
      dayColumnWidthRem,
    };
  }, [parsedTasks, dayColumnWidthRem, weekStartsOn]);

  const chromePrefix = useMemo(() => {
    const parts: string[] = [];
    if (showTaskRail) parts.push(`${railWidthRem}rem`);
    if (detailOpen) parts.push(`${detailWidthRem}rem`);
    return parts;
  }, [showTaskRail, railWidthRem, detailOpen, detailWidthRem]);

  const rowGridTemplate = useMemo(() => {
    if (chromePrefix.length === 0) return timeline?.gridTemplateColumns ?? "";
    return `${chromePrefix.join(" ")} ${timeline?.gridTemplateColumns ?? ""}`;
  }, [chromePrefix, timeline?.gridTemplateColumns]);

  // Day-grid children after # / detail: bar uses gridColumn offset for those leading cols.
  const dayGridOffset = (showTaskRail ? 1 : 0) + (detailOpen ? 1 : 0);

  useLayoutEffect(() => {
    const element = timelineTrackRef.current;
    if (!element || !timeline) return;

    const update = () => {
      const count = timeline.days.length;
      if (count <= 0) return;
      setPixelsPerDay(element.clientWidth / count);
    };

    update();
    const observer = new ResizeObserver(update);
    observer.observe(element);
    return () => observer.disconnect();
  }, [timeline, leftChromeRem]);

  // Land near the present instead of forcing the viewport back to old work.
  // Three prior weeks provide context while this week and upcoming work stay visible.
  useLayoutEffect(() => {
    const scroller = chartScrollRef.current;
    if (!scroller || !timeline) return;
    const focusDayIndex = Math.max(
      0,
      timeline.currentWeekStartIndex - GANTT_LEADING_CONTEXT_WEEKS * 7,
    );
    scroller.scrollLeft = focusDayIndex * pixelsPerDay;
  }, [
    timeline?.rangeStart,
    timeline?.days.length,
    timeline?.currentWeekStartIndex,
    pixelsPerDay,
    detailOpen,
    leftChromeRem,
  ]);

  const ganttHeaderActions = (
    <>
      <div
        data-tasker-gantt-search=""
        className="relative w-44 shrink-0 sm:w-72"
      >
        <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
        <Input
          nativeInput
          type="search"
          size="sm"
          value={searchQuery}
          onChange={(event) => setSearchQuery(event.target.value)}
          placeholder={t("tasks:gantt.searchPlaceholder")}
          style={{ paddingInlineStart: "2rem" }}
          className="h-8 overflow-hidden"
        />
      </div>

      {isMobile ? (
        <Button
          variant="outline"
          size="xs"
          className="h-7 min-h-0 shrink-0 touch-manipulation"
          onClick={() => setIsTaskRailOpen((current) => !current)}
        >
          {showTaskRail ? (
            <ChevronLeft className="size-3.5" />
          ) : (
            <ChevronRight className="size-3.5" />
          )}
          {showTaskRail
            ? t("tasks:gantt.hideTasks")
            : t("tasks:gantt.showTasks")}
        </Button>
      ) : null}
    </>
  );

  return (
    <ProjectLayout
      projectId={projectId}
      workspaceId={workspaceId}
      activeView="gantt"
      headerActions={ganttHeaderActions}
    >
      <PageTitle
        title={t("tasks:gantt.pageTitle", { name: project?.name })}
        hideAppName
      />
      <div
        className="flex h-full min-h-0 flex-col bg-background"
        data-tasker-view="gantt"
        data-tasker-gantt-granularity="week"
      >
        {!timeline || parsedTasks.length === 0 ? (
          <div className="flex flex-1 items-center justify-center px-6">
            <div className="max-w-sm text-center">
              <h2 className="text-sm font-semibold text-foreground">
                {t("tasks:gantt.noTasks")}
              </h2>
              <p className="mt-1 text-sm text-muted-foreground">
                {t("tasks:gantt.noTasksSubtitle")}
              </p>
            </div>
          </div>
        ) : scheduledTasks.length === 0 ? (
          <div className="flex flex-1 items-center justify-center px-6">
            <div className="max-w-sm text-center">
              <h2 className="text-sm font-semibold text-foreground">
                {t("tasks:gantt.noTasksFound")}
              </h2>
              <p className="mt-1 text-sm text-muted-foreground">
                {t("tasks:gantt.noTasksMatch", { query: searchQuery })}
              </p>
            </div>
          </div>
        ) : (
          /*
            Layout when a row is selected:
              [ # sticky ][ task detail ~10cm sticky ][ week buckets ]
            No floating/draggable inspector — content is flush right of the
            number rail; the date grid starts immediately after the detail col.
          */
          <div
            ref={chartScrollRef}
            className="min-h-0 flex-1 isolate overflow-auto overscroll-x-contain [-webkit-overflow-scrolling:touch]"
            data-tasker-gantt-scroller=""
          >
            <div
              className="relative min-w-max touch-pan-x touch-pan-y"
              style={{
                width: `${leftChromeRem + timeline.timelineMinWidthRem}rem`,
              }}
            >
              <div
                className="sticky top-0 z-30 grid border-b border-border bg-background shadow-sm"
                style={{ gridTemplateColumns: rowGridTemplate }}
              >
                {showTaskRail ? (
                  <div
                    className="sticky z-40 flex h-12 items-center border-r border-border bg-background px-2"
                    style={{ left: 0 }}
                  >
                    <p className="text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                      #
                    </p>
                  </div>
                ) : null}
                {detailOpen ? (
                  <div
                    className="sticky z-40 flex h-12 items-center border-r border-border bg-background px-2.5"
                    style={{ left: showTaskRail ? `${railWidthRem}rem` : 0 }}
                  >
                    <p className="truncate text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                      {t("tasks:gantt.taskColumn", { defaultValue: "Task" })}
                    </p>
                  </div>
                ) : null}
                {timeline.weeks.map((week) => (
                  <div
                    key={toCalendarDayString(week.start)}
                    className={cn(
                      "flex h-12 flex-col justify-center gap-0.5 border-r border-border px-2",
                      week.isCurrentWeek
                        ? "bg-primary/15 text-primary"
                        : "bg-background text-foreground",
                    )}
                    style={{
                      gridColumn: `${dayGridOffset + week.startIndex + 1} / span ${week.dayCount}`,
                    }}
                    data-tasker-gantt-week=""
                    data-week-start={toCalendarDayString(week.start)}
                    data-week-end={toCalendarDayString(week.end)}
                    data-current-week={week.isCurrentWeek ? "true" : undefined}
                  >
                    <span className="text-[9px] font-semibold uppercase leading-none tracking-wide text-muted-foreground">
                      {week.isCurrentWeek
                        ? t("tasks:gantt.thisWeek")
                        : t("tasks:gantt.week")}
                    </span>
                    <span className="text-[11px] font-semibold tabular-nums leading-none">
                      {formatGanttWeekRange(week.start, week.end)}
                    </span>
                  </div>
                ))}
              </div>

              <div className="relative">
                <div
                  ref={timelineTrackRef}
                  className="pointer-events-none absolute inset-y-0 z-0 grid"
                  style={{
                    left: `${leftChromeRem}rem`,
                    width: `${timeline.timelineMinWidthRem}rem`,
                    gridTemplateColumns: timeline.gridTemplateColumns,
                  }}
                >
                  {timeline.days.map((day, index) => {
                    const week = timeline.weeks[Math.floor(index / 7)];
                    const closesWeek = (index + 1) % 7 === 0;
                    return (
                      <div
                        key={`bg-line-${day.toISOString()}`}
                        className={cn(
                          "relative h-full min-h-0 bg-background",
                          closesWeek && "border-r border-border/70",
                          week?.isCurrentWeek && "bg-primary/5",
                        )}
                      >
                        {isToday(day) ? (
                          <span
                            aria-hidden
                            className="pointer-events-none absolute inset-y-0 left-1/2 w-px -translate-x-1/2 bg-primary"
                          />
                        ) : null}
                      </div>
                    );
                  })}
                </div>

                <div className="relative z-10 flex flex-col">
                  {scheduledTasks.map((task) => {
                    const isSelected = taskId === task.id;
                    // Selected row grows so inline title/body fit; others stay compact.
                    const rowMinClass = isSelected
                      ? "min-h-[9.5rem] items-stretch"
                      : "h-11 items-stretch sm:h-10";

                    return (
                      <div
                        key={task.id}
                        className={cn(
                          "grid overflow-hidden border-b border-border bg-background",
                          rowMinClass,
                        )}
                        style={{ gridTemplateColumns: rowGridTemplate }}
                        data-tasker-gantt-row=""
                        data-selected={isSelected ? "true" : undefined}
                      >
                        {showTaskRail ? (
                          <div
                            className="sticky z-20 overflow-hidden border-r border-border bg-background"
                            style={{ left: 0 }}
                          >
                            <button
                              type="button"
                              title={`${project?.slug ?? "MP"}-${task.number} · ${task.title}`}
                              className={cn(
                                "flex h-full w-full min-w-0 items-start gap-1 bg-background px-1.5 pt-2.5 text-left transition-colors hover:bg-muted",
                                isSelected && "bg-muted",
                              )}
                              onClick={() =>
                                selectTask(isSelected ? undefined : task.id)
                              }
                            >
                              <span
                                aria-hidden
                                className={cn(
                                  "mt-1 size-1.5 shrink-0 rounded-full",
                                  ganttStatusDotClass(task.status),
                                )}
                              />
                              <span className="font-mono text-[11px] font-semibold tabular-nums text-muted-foreground">
                                #{task.number}
                              </span>
                            </button>
                          </div>
                        ) : null}

                        {detailOpen ? (
                          <div
                            className={cn(
                              "sticky z-20 min-h-0 overflow-hidden border-r border-border bg-background",
                              isSelected ? "bg-card" : "bg-background",
                            )}
                            style={{
                              left: showTaskRail ? `${railWidthRem}rem` : 0,
                            }}
                          >
                            {isSelected ? (
                              <GanttInlineTaskDetail
                                taskId={task.id}
                                projectId={projectId}
                                workspaceId={workspaceId}
                                scheduleStart={
                                  selectedScheduled?.scheduleStart ??
                                  task.scheduleStart
                                }
                                scheduleEnd={
                                  selectedScheduled?.scheduleEnd ??
                                  task.scheduleEnd
                                }
                                onClose={() => selectTask(undefined)}
                              />
                            ) : (
                              <button
                                type="button"
                                className="flex h-full w-full items-start px-2 pt-2.5 text-left hover:bg-muted/60"
                                title={task.title}
                                onClick={() => selectTask(task.id)}
                              >
                                <span className="line-clamp-2 text-[11px] leading-snug text-muted-foreground">
                                  {task.title}
                                </span>
                              </button>
                            )}
                          </div>
                        ) : null}

                        <GanttTaskBar
                          task={task}
                          timeline={timeline}
                          pixelsPerDay={pixelsPerDay}
                          isMobile={isMobile}
                          selected={isSelected}
                          railOffsetColumns={dayGridOffset}
                          onOpenTask={() =>
                            selectTask(isSelected ? undefined : task.id)
                          }
                        />
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          </div>
        )}
      </div>
    </ProjectLayout>
  );
}
