import { TaskApiError, type TaskWriteResult } from "./task-api-client";
import type {
  TaskCommandRecovery,
  TaskCommandResolution,
  TaskCommandMetadata,
} from "./task-command-recovery";
import {
  captureTaskInput,
  isTaskCommandId,
  isTaskUuid,
  type TaskCreate,
  type TaskMutationOperation,
  type TaskPatch,
} from "./task-api-validation";

const createOperation = "lia_tasks_create_task_v1" as const;
const patchOperation = "lia_tasks_patch_task_v1" as const;
const operations = [createOperation, patchOperation] as const;

export class TaskIntentQueueError extends Error {
  readonly name = "TaskIntentQueueError";
  readonly attemptOutcome = "not_sent";
  constructor(
    readonly code: "pending_save" | "cancelled_follow_on" | "stale_command",
  ) {
    super(
      {
        pending_save:
          "Resolve or explicitly abandon the pending save before starting another.",
        cancelled_follow_on:
          "This edit was not sent because an earlier save did not complete.",
        stale_command:
          "This action belongs to a previous save. Check the current save status.",
      }[code],
    );
  }
}

export function assertTaskCommand(
  recovery: TaskCommandRecovery,
  operation: TaskMutationOperation,
  commandId: string,
) {
  if (
    !isTaskCommandId(commandId) ||
    recovery.getSnapshot(operation)?.commandId !== commandId
  ) {
    throw new TaskIntentQueueError("stale_command");
  }
}

type Admission = {
  isCurrent: () => boolean;
  signal?: AbortSignal;
  onCommand?: (metadata: TaskCommandMetadata) => void;
};
type Job = {
  kind: "create" | "patch" | "retry";
  operation: TaskMutationOperation;
  targetId: string | null;
  commandId: string | null;
  payload: Readonly<TaskCreate | TaskPatch> | null;
  resolution: TaskCommandResolution | null;
  admission: Admission;
  onCommand: Admission["onCommand"];
  resolve: (result: TaskCommandResolution) => void;
  reject: (error: unknown) => void;
  removeAbort: () => void;
};

/** Serializes first attempts, never retries implicitly and never retains cancelled payloads. */
export function createTaskIntentQueue(
  recovery: TaskCommandRecovery,
  isCurrent: () => boolean,
) {
  let disposed = false;
  let running = false;
  let activeJob: Job | null = null;
  const waiting: Job[] = [];
  // Observe verified committed state before consumer subscribers can dispose the lease.
  const unsubscribeResolution = recovery.subscribe(() => {
    const job = activeJob;
    if (!job || disposed) return;
    const view = recovery.getSnapshot(job.operation);
    if (
      view?.phase === "committed" &&
      view.commandId === job.commandId &&
      view.taskId &&
      (job.targetId === null || job.targetId === view.taskId)
    ) {
      job.resolution = Object.freeze({
        operation: job.operation,
        commandId: view.commandId,
        taskId: view.taskId,
        task: null,
        requiresRefetch: true,
      });
    }
  });
  const current = (admission: Admission) => {
    try {
      return (
        !disposed &&
        !admission.signal?.aborted &&
        admission.isCurrent() &&
        !disposed &&
        !admission.signal?.aborted &&
        isCurrent()
      );
    } catch {
      return false;
    }
  };
  function cancelWaiting(error: Error) {
    for (const job of waiting.splice(0)) {
      job.removeAbort();
      job.payload = null;
      job.onCommand = undefined;
      job.reject(error);
    }
  }
  function unresolved(except?: TaskMutationOperation) {
    return operations.some((operation) => {
      if (operation === except) return false;
      const view = recovery.getSnapshot(operation);
      return (
        view !== null && view.phase !== "committed" && view.phase !== "rejected"
      );
    });
  }
  function resolution(
    job: Job,
    result: TaskWriteResult | null,
  ): TaskCommandResolution {
    const confirmed = job.resolution;
    if (
      !confirmed ||
      (result &&
        (result.commandId !== confirmed.commandId ||
          result.task.id !== confirmed.taskId))
    )
      throw new TaskApiError("invalid_response", "unknown");
    return confirmed;
  }
  async function pump() {
    if (running || disposed) return;
    const job = waiting.shift();
    if (!job) return;
    running = true;
    activeJob = job;
    let dispatched = false;
    job.removeAbort();
    try {
      if (!current(job.admission))
        throw new TaskApiError("scope_changed", "not_sent");
      if (job.kind === "retry") {
        assertTaskCommand(recovery, job.operation, job.commandId!);
        if (unresolved(job.operation))
          throw new TaskIntentQueueError("pending_save");
      } else if (unresolved()) {
        throw new TaskIntentQueueError("pending_save");
      }
      dispatched = true;
      let admitted = true;
      const attempt = {
        isCurrent: () => {
          admitted &&= current(job.admission);
          return admitted;
        },
        onCommand: (metadata: TaskCommandMetadata) => {
          // Exact recovery allocation, before global notifications: never infer from
          // another form's shared snapshot or adopt a sibling's resolution.
          job.commandId = metadata.commandId;
          if (attempt.isCurrent()) return job.onCommand?.(metadata);
        },
      };
      const request =
        job.kind === "retry"
          ? recovery.retry(job.operation, { isCurrent: attempt.isCurrent })
          : job.kind === "create"
            ? recovery.create(job.payload as TaskCreate, attempt)
            : recovery.patch(job.targetId!, job.payload as TaskPatch, attempt);
      // Recovery captured its own immutable request synchronously. Do not retain another copy.
      job.payload = null;
      job.onCommand = undefined;
      const result = await request;
      if (disposed || !isCurrent())
        throw new TaskApiError(
          "scope_changed",
          job.resolution ? "committed" : "unknown",
        );
      job.resolve(resolution(job, result));
    } catch (error) {
      if (dispatched)
        cancelWaiting(new TaskIntentQueueError("cancelled_follow_on"));
      job.reject(error);
    } finally {
      job.payload = null;
      job.onCommand = undefined;
      job.resolution = null;
      activeJob = null;
      running = false;
      queueMicrotask(() => {
        void pump();
      });
    }
  }
  function enqueue(
    fields: Pick<
      Job,
      "kind" | "operation" | "targetId" | "commandId" | "payload"
    >,
    admission: Admission,
  ): Promise<TaskCommandResolution> {
    const captured = Object.freeze({
      isCurrent: admission.isCurrent,
      signal: admission.signal,
    });
    const onCommand = admission.onCommand;
    if (!current(captured))
      return Promise.reject(new TaskApiError("scope_changed", "not_sent"));
    return new Promise((resolve, reject) => {
      const job: Job = {
        ...fields,
        admission: captured,
        onCommand,
        resolve,
        reject,
        removeAbort: () => undefined,
        resolution: null,
      };
      const abort = () => {
        const index = waiting.indexOf(job);
        if (index < 0) return;
        waiting.splice(index, 1);
        job.payload = null;
        job.onCommand = undefined;
        job.removeAbort();
        reject(new TaskApiError("scope_changed", "not_sent"));
      };
      job.removeAbort = () =>
        captured.signal?.removeEventListener("abort", abort);
      waiting.push(job);
      captured.signal?.addEventListener("abort", abort, { once: true });
      if (captured.signal?.aborted) abort();
      queueMicrotask(() => {
        void pump();
      });
    });
  }
  return Object.freeze({
    /** Wire directly to recovery.onResolved before publishing to any UI observers. */
    recordResolution(value: TaskCommandResolution) {
      const job = activeJob;
      if (
        disposed ||
        !job ||
        value.commandId !== job.commandId ||
        value.operation !== job.operation ||
        (job.targetId !== null && value.taskId !== job.targetId)
      )
        return;
      job.resolution = Object.freeze(structuredClone(value));
    },
    async create(value: TaskCreate, admission: Admission) {
      if (unresolved()) throw new TaskIntentQueueError("pending_save");
      let payload: TaskCreate;
      try {
        payload = captureTaskInput("create", value);
      } catch {
        throw new TaskApiError("invalid_input", "not_sent");
      }
      return enqueue(
        {
          kind: "create",
          operation: createOperation,
          targetId: null,
          commandId: null,
          payload,
        },
        admission,
      );
    },
    async patch(taskId: string, value: TaskPatch, admission: Admission) {
      if (unresolved()) throw new TaskIntentQueueError("pending_save");
      let payload: TaskPatch;
      try {
        if (!isTaskUuid(taskId)) throw new Error();
        payload = captureTaskInput("patch", value);
      } catch {
        throw new TaskApiError("invalid_input", "not_sent");
      }
      return enqueue(
        {
          kind: "patch",
          operation: patchOperation,
          targetId: taskId,
          commandId: null,
          payload,
        },
        admission,
      );
    },
    async retry(
      operation: TaskMutationOperation,
      commandId: string,
      admission: Admission,
    ) {
      if (!current(admission))
        throw new TaskApiError("scope_changed", "not_sent");
      assertTaskCommand(recovery, operation, commandId);
      return enqueue(
        { kind: "retry", operation, targetId: null, commandId, payload: null },
        admission,
      );
    },
    dispose() {
      disposed = true;
      unsubscribeResolution();
      if (activeJob?.resolution)
        activeJob.resolution = Object.freeze({
          ...activeJob.resolution,
          task: null,
          requiresRefetch: true,
        });
      cancelWaiting(new TaskApiError("scope_changed", "not_sent"));
    },
  });
}

export type TaskIntentQueue = ReturnType<typeof createTaskIntentQueue>;
