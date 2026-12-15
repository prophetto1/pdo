import { parseTaskCalendarDate } from "../../donor/apps/web/src/lib/gantt-dates";

/** Minimal shape a task needs to appear on a date-based view. */
export type SchedulableTask = {
  id: string;
  title: string;
  number: number | null;
  startDate: string | null;
  dueDate: string | null;
  labels?: ReadonlyArray<{
    id: string;
    name: string;
    color: string;
  }>;
};

export type Scheduled<TTask> = TTask & {
  scheduleStart: Date;
  scheduleEnd: Date;
};

export type ScheduleSource<TTask> = {
  columns: ReadonlyArray<{ tasks: ReadonlyArray<TTask> }>;
  plannedTasks: ReadonlyArray<TTask>;
};

/**
 * Task dates are civil calendar days in Lia, not instants. Keep both day-only
 * and API UTC-midnight values on their stored day instead of applying the
 * browser's timezone offset.
 */
export function parseTaskDate(value: string | null | undefined): Date | null {
  const parsed = parseTaskCalendarDate(value);
  if (!parsed || !value) return null;

  const civilDate = /^(\d{4})-(\d{2})-(\d{2})(?:$|T)/.exec(value.trim());
  if (!civilDate) return parsed;

  const [, year, month, day] = civilDate;
  if (
    parsed.getFullYear() !== Number(year) ||
    parsed.getMonth() !== Number(month) - 1 ||
    parsed.getDate() !== Number(day)
  ) {
    return null;
  }

  return parsed;
}

/**
 * A task only needs one date to be schedulable. A missing side falls back to
 * the other and reversed ranges are normalized rather than dropped.
 */
export function toScheduledTask<TTask extends SchedulableTask>(
  task: TTask,
): Scheduled<TTask> | null {
  const parsedStart =
    parseTaskDate(task.startDate) ?? parseTaskDate(task.dueDate);
  const parsedEnd =
    parseTaskDate(task.dueDate) ?? parseTaskDate(task.startDate);

  if (!parsedStart || !parsedEnd) return null;

  const scheduleStart = parsedStart <= parsedEnd ? parsedStart : parsedEnd;
  const scheduleEnd = parsedEnd >= parsedStart ? parsedEnd : parsedStart;

  return { ...task, scheduleStart, scheduleEnd };
}

/** Flatten active board columns and planned tasks into start-date order. */
export function toScheduledTasks<TTask extends SchedulableTask>(
  source: ScheduleSource<TTask> | undefined | null,
): Array<Scheduled<TTask>>;
export function toScheduledTasks(
  source: ScheduleSource<SchedulableTask> | undefined | null,
): Array<Scheduled<SchedulableTask>>;
export function toScheduledTasks<TTask extends SchedulableTask>(
  source: ScheduleSource<TTask> | undefined | null,
): Array<Scheduled<TTask>> {
  const tasks = [
    ...(source?.columns.flatMap((column) => column.tasks) ?? []),
    ...(source?.plannedTasks ?? []),
  ];

  return tasks
    .map(toScheduledTask)
    .filter((task): task is Scheduled<TTask> => task !== null)
    .sort(
      (left, right) =>
        left.scheduleStart.getTime() - right.scheduleStart.getTime(),
    );
}
