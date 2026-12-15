import type { LiaTaskCommandEffects } from "./lia-task-command.js";
import type { LiaTaskErrorCode } from "./lia-task-failure.js";

/** General diagnostics are separately sanitized/bounded; never use the audit writer. */
export type NativeTaskDiagnosticEvent = Readonly<{
  event: "lia.tasks.authority.denied" | "lia.tasks.domain.failure" | "lia.tasks.command.replayed";
  operationId?: string;
  code?: LiaTaskErrorCode;
  requestId?: string;
  traceId?: string;
  spanId?: string;
}>;

export type TaskerMutationCommittedLog = {
  event: "tasker.mutation.committed";
  operation: string;
  projectPublicId: string;
  taskCount: number;
  activityCount: number;
  notificationCount: number;
  elapsedMs: number;
};

export type TaskerSearchCompletedLog = {
  event: "tasker.search.completed";
  projectPublicId: string;
  queryLength: number;
  type: string;
  resultCount: number;
  elapsedMs: number;
};

export type TaskerNotificationMutatedLog = {
  event: "tasker.notification.mutated";
  operation: "mark-read" | "mark-all-read" | "clear-all";
  affectedCount: number;
  projectPublicId: string;
};

export type TaskerMoveCompletedLog = {
  event: "tasker.move.completed";
  sourceProjectId: string;
  destinationProjectId: string;
  movedCount: number;
  elapsedMs: number;
};

export type TaskerMoveRejectedLog = {
  event: "tasker.move.rejected";
  reason: string;
  sourceProjectId: string;
  destinationProjectId: string;
};

export type TaskerReminderSweepCompletedLog = {
  event: "tasker.reminder_sweep.completed";
  scanned: number;
  eligible: number;
  inserted: number;
  deduplicated: number;
  failed: number;
  elapsedMs: number;
};

export type TaskerStructuredLog =
  | Parameters<NonNullable<LiaTaskCommandEffects["onCommittedAudit"]>>[0]
  | TaskerMutationCommittedLog
  | TaskerSearchCompletedLog
  | TaskerNotificationMutatedLog
  | TaskerMoveCompletedLog
  | TaskerMoveRejectedLog
  | TaskerReminderSweepCompletedLog;

export type TaskerStructuredLogWriter = (payload: TaskerStructuredLog) => void;

export const runTaskerBestEffort = (effect: () => unknown): void => {
  try {
    void Promise.resolve(effect()).catch(() => undefined);
  } catch {
    // Persisted Tasker state and the public response remain authoritative.
  }
};

export const emitTaskerStructuredLogBestEffort = (
  writer: TaskerStructuredLogWriter,
  payload: TaskerStructuredLog,
): void => runTaskerBestEffort(() => writer(payload));

export const emitTaskerStructuredLog: TaskerStructuredLogWriter = (payload) => {
  if (payload.event === "lia.tasks.command.committed") {
    const { event, operationId, requestId, outcome } = payload;
    console.info(JSON.stringify({ event, operationId, requestId, outcome }));
    return;
  }

  // Tasker process logs go to general diagnostics in PDO.
  const fields: Record<string, unknown> = { ...payload };
  delete fields.projectPublicId;
  delete fields.sourceProjectId;
  delete fields.destinationProjectId;
  console.info(JSON.stringify(fields));
};
