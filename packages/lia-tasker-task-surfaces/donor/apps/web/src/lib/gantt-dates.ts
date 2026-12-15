// @ts-nocheck
import {
  addWeeks,
  differenceInCalendarDays,
  eachDayOfInterval,
  eachWeekOfInterval,
  endOfWeek,
  isSameDay,
  parseISO,
  startOfDay,
  startOfWeek,
} from "date-fns";

/**
 * Calendar-day helpers for Gantt and task date fields.
 * Always persist/display as local YYYY-MM-DD — never UTC midnight ISO
 * (toISOString shifts the calendar day behind the user in many timezones).
 */

/** Persist as local calendar YYYY-MM-DD. */
export function toCalendarDayString(d: Date): string {
  const local = startOfDay(d);
  const y = local.getFullYear();
  const m = String(local.getMonth() + 1).padStart(2, "0");
  const day = String(local.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

/**
 * Parse API/task date values onto a local calendar day.
 * "2026-07-18" and "2026-07-18T00:00:00.000Z" both mean July 18 on the Gantt.
 */
export function parseTaskCalendarDate(value: string | null | undefined): Date | null {
  if (!value) return null;
  const dayOnly = /^(\d{4})-(\d{2})-(\d{2})/.exec(value.trim());
  if (dayOnly) {
    const year = Number(dayOnly[1]);
    const month = Number(dayOnly[2]) - 1;
    const day = Number(dayOnly[3]);
    const local = new Date(year, month, day);
    return Number.isNaN(local.getTime()) ? null : startOfDay(local);
  }
  const parsed = parseISO(value);
  return Number.isNaN(parsed.getTime()) ? null : startOfDay(parsed);
}

/** Map a calendar day onto the same `days[]` array the Gantt header renders. */
export function indexInDays(date: Date, days: Date[]): number {
  if (days.length === 0) return -1;
  for (let i = 0; i < days.length; i++) {
    if (isSameDay(days[i], date)) return i;
  }
  return differenceInCalendarDays(startOfDay(date), startOfDay(days[0]));
}

export function getBarGridColumns(
  scheduleStart: Date,
  scheduleEnd: Date,
  days: Date[],
): { barInView: boolean; lineStart: number; lineEnd: number } {
  const trackCount = days.length;
  const startIndex = indexInDays(scheduleStart, days);
  const endIndex = indexInDays(scheduleEnd, days);
  const barInView =
    trackCount > 0 &&
    endIndex >= 0 &&
    startIndex < trackCount &&
    endIndex >= startIndex;
  if (!barInView) {
    return { barInView: false, lineStart: 1, lineEnd: 1 };
  }
  const clampedStart = Math.max(0, Math.min(startIndex, trackCount - 1));
  const clampedEnd = Math.max(clampedStart, Math.min(endIndex, trackCount - 1));
  // CSS grid lines are 1-based; end line is exclusive → inclusive day end + 2.
  const lineStart = clampedStart + 1;
  const lineEnd = clampedEnd + 2;
  return { barInView: true, lineStart, lineEnd };
}

/** Normalize schedule start/end so start ≤ end (swap if inverted). */
export function normalizeScheduleRange(
  start: Date,
  end: Date,
): { start: Date; end: Date } {
  if (start.getTime() <= end.getTime()) return { start, end };
  return { start: end, end: start };
}

type GanttWeekStartsOn = 0 | 1;

type GanttWeeklyCalendarInput = {
  earliest: Date;
  latest: Date;
  today?: Date;
  weekStartsOn: GanttWeekStartsOn;
  trailingWeeks?: number;
};

/**
 * Build a week-aligned calendar while retaining one Date per day for precise
 * task-bar placement and drag/resize updates.
 */
export function buildGanttWeeklyCalendar({
  earliest,
  latest,
  today = new Date(),
  weekStartsOn,
  trailingWeeks = 4,
}: GanttWeeklyCalendarInput) {
  const calendarToday = startOfDay(today);
  const calendarEarliest = startOfDay(earliest);
  const calendarLatest = startOfDay(latest);
  const firstRelevantDay =
    calendarEarliest < calendarToday ? calendarEarliest : calendarToday;
  const lastRelevantDay =
    calendarLatest > calendarToday ? calendarLatest : calendarToday;
  const rangeStart = startOfWeek(firstRelevantDay, { weekStartsOn });
  const rangeEnd = addWeeks(
    endOfWeek(lastRelevantDay, { weekStartsOn }),
    trailingWeeks,
  );
  const days = eachDayOfInterval({ start: rangeStart, end: rangeEnd }).map(
    (day) => startOfDay(day),
  );
  const currentWeekStart = startOfWeek(calendarToday, { weekStartsOn });
  const currentWeekStartIndex = Math.max(
    0,
    differenceInCalendarDays(currentWeekStart, rangeStart),
  );
  const weeks = eachWeekOfInterval(
    { start: rangeStart, end: rangeEnd },
    { weekStartsOn },
  ).map((start) => {
    const normalizedStart = startOfDay(start);
    const end = startOfDay(endOfWeek(normalizedStart, { weekStartsOn }));
    return {
      start: normalizedStart,
      end,
      startIndex: differenceInCalendarDays(normalizedStart, rangeStart),
      dayCount: differenceInCalendarDays(end, normalizedStart) + 1,
      isCurrentWeek: isSameDay(normalizedStart, currentWeekStart),
    };
  });

  return {
    days,
    weeks,
    rangeStart,
    rangeEnd,
    currentWeekStartIndex,
  };
}
