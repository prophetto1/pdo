import { and, eq, isNotNull, lte } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { resolveTaskerProjectAccess } from "../current-project-membership.js";
import { lockTarget } from "../database/lock-target.js";
import type { TaskerDatabase } from "../database/session-store.js";
import {
  columnTable,
  liaOrganizationTable,
  liaProjectTable,
  liaUserTimePreferenceTable,
  notificationTable,
  taskTable,
} from "../database/schema.js";
import type { NotificationCreatedListener } from "../notification/service.js";
import {
  emitTaskerStructuredLog,
  emitTaskerStructuredLogBestEffort,
  runTaskerBestEffort,
  type TaskerStructuredLogWriter,
} from "../observability.js";
import { acquireProjectTransactionLocks } from "../project-transaction-lock.js";

export const DUE_DATE_REMINDER_INTERVAL_MS = 5 * 60 * 1_000;

export type DueDateReminderStage = "one-day" | "due-day" | "overdue";

export type DueDateReminderSweepResult = {
  scanned: number;
  eligible: number;
  inserted: number;
  deduplicated: number;
  failed: number;
  elapsedMs: number;
};

type LocalCalendarTime = {
  dateLabel: string;
  hour: number;
  minute: number;
};

const dateLabelOrdinal = (label: string): number | null => {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(label);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const ordinal = Date.UTC(year, month - 1, day);
  const roundTrip = new Date(ordinal).toISOString().slice(0, 10);
  return roundTrip === label ? ordinal : null;
};

const localCalendarTime = (
  now: Date,
  requestedTimezone: string | null | undefined,
): LocalCalendarTime => {
  const timezone = requestedTimezone?.trim() || "UTC";
  let formatter: Intl.DateTimeFormat;
  try {
    formatter = new Intl.DateTimeFormat("en-CA", {
      timeZone: timezone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    });
  } catch {
    formatter = new Intl.DateTimeFormat("en-CA", {
      timeZone: "UTC",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    });
  }
  const values = new Map(
    formatter
      .formatToParts(now)
      .filter((part) => part.type !== "literal")
      .map((part) => [part.type, part.value]),
  );
  return {
    dateLabel: `${values.get("year")}-${values.get("month")}-${values.get("day")}`,
    hour: Number(values.get("hour")),
    minute: Number(values.get("minute")),
  };
};

/**
 * Selects only the stage that is current at this instant. The due label comes
 * from the stored timestamp's UTC calendar components and is intentionally not
 * timezone-converted.
 */
export const resolveDueDateReminderStage = (input: {
  dueDateLabel: string;
  now: Date;
  timezone?: string | null;
}): DueDateReminderStage | null => {
  const dueOrdinal = dateLabelOrdinal(input.dueDateLabel);
  if (dueOrdinal === null) return null;
  const local = localCalendarTime(input.now, input.timezone);
  if (local.hour < 9) return null;
  const localOrdinal = dateLabelOrdinal(local.dateLabel);
  if (localOrdinal === null) return null;
  const daysUntilDue = Math.round(
    (dueOrdinal - localOrdinal) / (24 * 60 * 60 * 1_000),
  );
  if (daysUntilDue === 1) return "one-day";
  if (daysUntilDue === 0) return "due-day";
  if (daysUntilDue < 0) return "overdue";
  return null;
};

type ReminderCandidate = {
  taskId: string;
  projectInternalId: string;
};

type CandidateResult = {
  eligible: boolean;
  inserted: boolean;
  organizationPublicId?: string;
  projectPublicId?: string;
  recipientUserId?: string;
};

const isAccessRejection = (error: unknown): boolean =>
  error instanceof HTTPException &&
  (error.status === 403 || error.status === 404);

export class DrizzleDueDateReminderService {
  constructor(
    private readonly database: TaskerDatabase,
    private readonly onNotificationsCreated?: NotificationCreatedListener,
    private readonly now: () => Date = () => new Date(),
    private readonly emitStructuredLog: TaskerStructuredLogWriter =
      emitTaskerStructuredLog,
  ) {}

  private async processCandidate(
    candidate: ReminderCandidate,
    now: Date,
  ): Promise<CandidateResult> {
    try {
      const result = await this.database.transaction(async (transaction) => {
        const database = transaction as unknown as TaskerDatabase;
        await acquireProjectTransactionLocks(
          database,
          [candidate.projectInternalId],
          "shared",
        );

        const [task] = await database
          .select({
            id: taskTable.id,
            projectId: taskTable.projectId,
            assigneeId: taskTable.userId,
            dueDate: taskTable.dueDate,
            status: taskTable.status,
            title: taskTable.title,
          })
          .from(taskTable)
          .where(
            and(
              eq(taskTable.id, candidate.taskId),
              eq(taskTable.projectId, candidate.projectInternalId),
            ),
          )
          .limit(1)
          .for("update", { of: lockTarget(taskTable) });
        if (!task?.assigneeId || !task.dueDate) {
          return { eligible: false, inserted: false };
        }

        const [project] = await database
          .select({
            projectPublicId: liaProjectTable.projectPublicId,
            organizationInternalId: liaProjectTable.organizationId,
            organizationPublicId: liaOrganizationTable.publicId,
          })
          .from(liaProjectTable)
          .innerJoin(
            liaOrganizationTable,
            eq(liaOrganizationTable.id, liaProjectTable.organizationId),
          )
          .where(eq(liaProjectTable.id, task.projectId))
          .limit(1);
        if (!project) return { eligible: false, inserted: false };

        const recipientContext: TaskerAuthorizationContext = {
          userId: task.assigneeId,
          membershipRole: "viewer",
          projectInternalId: task.projectId,
          projectPublicId: project.projectPublicId,
          organizationInternalId: project.organizationInternalId,
          organizationPublicId: project.organizationPublicId,
        };
        const liveContext = await resolveTaskerProjectAccess(
          database,
          recipientContext,
          { access: "read", lockAuthorityRows: true },
        );

        const [workflowRows, timePreferenceRows] = await Promise.all([
          database
            .select({ isFinal: columnTable.isFinal })
            .from(columnTable)
            .where(
              and(
                eq(columnTable.projectId, liveContext.projectInternalId),
                eq(columnTable.slug, task.status),
              ),
            )
            .limit(1)
            .for("share"),
          database
            .select({ timezone: liaUserTimePreferenceTable.preferredTimezone })
            .from(liaUserTimePreferenceTable)
            .where(eq(liaUserTimePreferenceTable.userId, task.assigneeId))
            .limit(1),
        ]);
        const workflow = workflowRows[0];
        const timePreference = timePreferenceRows[0];
        if (task.status === "archived" || workflow?.isFinal) {
          return { eligible: false, inserted: false };
        }

        const dueDateLabel = task.dueDate.toISOString().slice(0, 10);
        const stage = resolveDueDateReminderStage({
          dueDateLabel,
          now,
          timezone: timePreference?.timezone,
        });
        if (!stage) return { eligible: false, inserted: false };

        const type = stage === "overdue" ? "task_overdue" : "due_date_reminder";
        const title =
          stage === "one-day"
            ? "Task due tomorrow"
            : stage === "due-day"
              ? "Task due today"
              : "Task overdue";
        const inserted = await database
          .insert(notificationTable)
          .values({
            projectId: liveContext.projectInternalId,
            userId: task.assigneeId,
            taskId: task.id,
            type,
            title,
            content: null,
            eventData: {
              taskTitle: task.title,
              dueDate: dueDateLabel,
              reminderStage: stage,
            },
            dedupeKey: `due:${task.assigneeId}:${task.id}:${dueDateLabel}:${stage}`,
          })
          .onConflictDoNothing()
          .returning({ id: notificationTable.id });

        return {
          eligible: true,
          inserted: inserted.length > 0,
          organizationPublicId: liveContext.organizationPublicId,
          projectPublicId: liveContext.projectPublicId,
          recipientUserId: task.assigneeId,
        };
      });
      return result;
    } catch (error) {
      if (isAccessRejection(error)) {
        return { eligible: false, inserted: false };
      }
      throw error;
    }
  }

  async sweep(at: Date = this.now()): Promise<DueDateReminderSweepResult> {
    const startedAt = Date.now();
    const latestCandidateDueDate = new Date(
      at.getTime() + 3 * 24 * 60 * 60 * 1_000,
    );
    const candidates = await this.database
      .select({
        taskId: taskTable.id,
        projectInternalId: taskTable.projectId,
      })
      .from(taskTable)
      .where(
        and(
          isNotNull(taskTable.userId),
          isNotNull(taskTable.dueDate),
          lte(taskTable.dueDate, latestCandidateDueDate),
        ),
      );

    const result: DueDateReminderSweepResult = {
      scanned: candidates.length,
      eligible: 0,
      inserted: 0,
      deduplicated: 0,
      failed: 0,
      elapsedMs: 0,
    };
    for (const candidate of candidates) {
      try {
        const outcome = await this.processCandidate(candidate, at);
        if (!outcome.eligible) continue;
        result.eligible += 1;
        if (outcome.inserted) {
          result.inserted += 1;
          if (
            outcome.organizationPublicId &&
            outcome.projectPublicId &&
            outcome.recipientUserId
          ) {
            runTaskerBestEffort(() =>
              this.onNotificationsCreated?.({
                organizationPublicId: outcome.organizationPublicId as string,
                projectPublicId: outcome.projectPublicId as string,
                recipientUserIds: [outcome.recipientUserId as string],
              }),
            );
          }
        } else {
          result.deduplicated += 1;
        }
      } catch {
        result.failed += 1;
      }
    }
    result.elapsedMs = Date.now() - startedAt;
    emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
      event: "tasker.reminder_sweep.completed",
      ...result,
    });
    return result;
  }
}

type TimerHandle = ReturnType<typeof setInterval> & { unref?: () => void };

export type DueDateReminderSchedulerDependencies = {
  intervalMs?: number;
  schedule?: (callback: () => void, intervalMs: number) => TimerHandle;
  cancel?: (handle: TimerHandle) => void;
};

/** Starts one immediate sweep and serializes every later interval sweep. */
export class DueDateReminderScheduler {
  private timer: TimerHandle | null = null;
  private inFlight: Promise<DueDateReminderSweepResult> | null = null;

  constructor(
    private readonly service: Pick<DrizzleDueDateReminderService, "sweep">,
    private readonly dependencies: DueDateReminderSchedulerDependencies = {},
  ) {}

  private trigger(): Promise<DueDateReminderSweepResult> {
    if (this.inFlight) return this.inFlight;
    this.inFlight = this.service.sweep().finally(() => {
      this.inFlight = null;
    });
    return this.inFlight;
  }

  start(): void {
    if (this.timer) return;
    void this.trigger().catch(() => undefined);
    const schedule = this.dependencies.schedule ?? setInterval;
    this.timer = schedule(() => {
      void this.trigger().catch(() => undefined);
    }, this.dependencies.intervalMs ?? DUE_DATE_REMINDER_INTERVAL_MS);
    this.timer.unref?.();
  }

  async stop(): Promise<void> {
    if (this.timer) {
      const cancel = this.dependencies.cancel ?? clearInterval;
      cancel(this.timer);
      this.timer = null;
    }
    await this.inFlight?.catch(() => undefined);
  }
}
