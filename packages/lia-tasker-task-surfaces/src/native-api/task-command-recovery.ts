import {
  TaskApiError,
  type TaskApiClient,
  type TaskClientScope,
  type TaskWriteResult,
} from "./task-api-client";
import {
  captureTaskInput,
  isRecord,
  isTaskCommandId,
  isTaskUuid,
  type TaskCreate,
  type TaskDetail,
  type TaskMutationOperation,
  type TaskPatch,
} from "./task-api-validation";

const createOperation = "lia_tasks_create_task_v1" as const;
const patchOperation = "lia_tasks_patch_task_v1" as const;
const operations = [createOperation, patchOperation] as const;
const hintPrefix = "lia.tasks.pending.v1:";
// The full Tasks surface and dock must share their host's scoped controller.
// Enforce this even when sessionStorage is unavailable or supplied via wrappers.
const recoveryOwners = new Map<
  string,
  { token: symbol; isCurrent: () => boolean }
>();
type HintStorage = Pick<
  Storage,
  "getItem" | "setItem" | "removeItem" | "key" | "length"
>;
export type TaskCommandPhase =
  "sending" | "unknown" | "retryable" | "rejected" | "committed";
export type TaskCommandView = Readonly<{
  operation: TaskMutationOperation;
  commandId: string;
  phase: TaskCommandPhase;
  taskId: string | null;
  referenceId: string | null;
  message: string;
  canRetry: boolean;
  canAbandon: boolean;
  checking: boolean;
}>;
export type TaskCommandResolution = Readonly<{
  operation: TaskMutationOperation;
  commandId: string;
  taskId: string;
  task: TaskDetail | null;
  /** Reconciliation/replay is historical; callers invalidate/refetch current state. */
  requiresRefetch: boolean;
}>;
/** Assignment only: neither transmission nor commitment is established by this metadata. */
export type TaskCommandMetadata = Readonly<{
  operation: TaskMutationOperation;
  commandId: string;
  taskId: string | null;
}>;
export type TaskCommandOptions<Metadata = TaskCommandMetadata> = Readonly<{
  onCommand?: (metadata: Metadata) => void;
  isCurrent?: () => boolean;
}>;

/** Capture callback references before enqueue; never invoke caller-supplied accessors. */
export function captureTaskCommandOptions<Metadata = TaskCommandMetadata>(
  value?: TaskCommandOptions<Metadata>,
): TaskCommandOptions<Metadata> {
  if (value === undefined) return Object.freeze({});
  try {
    if (!isRecord(value)) throw new Error();
    const captured: Record<string, unknown> = Object.create(null);
    for (const key of Reflect.ownKeys(value)) {
      if (key !== "isCurrent" && key !== "onCommand") throw new Error();
      const descriptor = Object.getOwnPropertyDescriptor(value, key);
      if (!descriptor?.enumerable || !("value" in descriptor))
        throw new Error();
      if (
        descriptor.value !== undefined &&
        typeof descriptor.value !== "function"
      )
        throw new Error();
      captured[key] = descriptor.value;
    }
    return Object.freeze(captured);
  } catch {
    throw new TaskApiError("invalid_input", "not_sent");
  }
}

function attemptCurrent(options: TaskCommandOptions) {
  try {
    return !options.isCurrent || options.isCurrent() === true;
  } catch {
    return false;
  }
}

/** A failed admission ends this attempt, even if a later predicate call would revive it. */
function captureAttempt(options?: TaskCommandOptions): TaskCommandOptions {
  const captured = captureTaskCommandOptions(options);
  let denied = false;
  return Object.freeze({
    onCommand: captured.onCommand,
    isCurrent: () => {
      denied ||= !attemptCurrent(captured);
      return !denied;
    },
  });
}

function assigned(options: TaskCommandOptions, metadata: TaskCommandMetadata) {
  try {
    // An async UI observer must not block transmission or create an unhandled rejection.
    void Promise.resolve(options.onCommand?.(metadata)).catch(() => undefined);
  } catch {
    /* Assignment observers cannot change save bookkeeping or durable outcomes. */
  }
}
type Pending = {
  operation: TaskMutationOperation;
  commandId: string;
  targetId: string | null;
  payload: Readonly<TaskCreate | TaskPatch> | null;
  uncertain: boolean;
  view: TaskCommandView;
  poll: AbortController | null;
  check: Promise<TaskCommandView | null> | null;
};

export function taskCommandHintKey(
  scope: TaskClientScope,
  operation: TaskMutationOperation,
): string {
  return (
    hintPrefix +
    encodeURIComponent(
      JSON.stringify([
        scope.accountUserId,
        scope.organizationPublicId,
        scope.projectPublicId,
        operation,
      ]),
    )
  );
}

/** Call at logout/account switch, not just project navigation. No payload is ever stored. */
export function clearTaskCommandHints(
  storage: HintStorage | null,
  accountUserId?: string,
): void {
  if (!storage) return;
  try {
    const remove: string[] = [];
    for (let i = 0; i < storage.length; i++) {
      const key = storage.key(i);
      if (!key?.startsWith(hintPrefix)) continue;
      let owner: unknown;
      try {
        owner = JSON.parse(
          decodeURIComponent(key.slice(hintPrefix.length)),
        )?.[0];
      } catch {
        /* Remove malformed hints as well. */
      }
      if (
        accountUserId === undefined ||
        owner === undefined ||
        owner === accountUserId
      )
        remove.push(key);
    }
    for (const key of remove) storage.removeItem(key);
  } catch {
    /* In-memory recovery remains usable when storage is denied. */
  }
}

function wait(milliseconds: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new Error("Recovery stopped."));
      return;
    }
    const abort = () => {
      clearTimeout(timer);
      reject(new Error("Recovery stopped."));
    };
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", abort);
      resolve();
    }, milliseconds);
    signal.addEventListener("abort", abort, { once: true });
  });
}

export function createTaskCommandRecovery({
  client,
  storage,
  onResolved = () => undefined,
  randomUUID = () => crypto.randomUUID(),
  sleep = wait,
}: {
  client: TaskApiClient;
  storage: HintStorage | null;
  onResolved?: (resolution: TaskCommandResolution) => void;
  randomUUID?: () => string;
  sleep?: (milliseconds: number, signal: AbortSignal) => Promise<void>;
}) {
  if (!client.isCurrent()) throw new TaskApiError("scope_changed", "not_sent");
  const ownerKey = JSON.stringify([
    client.scope.accountUserId,
    client.scope.organizationPublicId,
    client.scope.projectPublicId,
  ]);
  if (recoveryOwners.get(ownerKey)?.isCurrent())
    throw new Error(
      "Task recovery already has a live owner for this scope. Reuse that controller.",
    );
  const ownerToken = Symbol("task-recovery-owner");
  const pending = new Map<TaskMutationOperation, Pending>();
  const listeners = new Set<() => void>();
  let disposed = false;
  recoveryOwners.set(ownerKey, {
    token: ownerToken,
    isCurrent: () => !disposed && client.isCurrent(),
  });
  const ownsScope = () => recoveryOwners.get(ownerKey)?.token === ownerToken;
  const active = () => !disposed && ownsScope() && client.isCurrent();
  const current = (record: Pending) =>
    active() && pending.get(record.operation) === record;
  const hint = (
    operation: TaskMutationOperation,
    commandId: string | null,
    expectedCommandId?: string,
  ) => {
    try {
      const key = taskCommandHintKey(client.scope, operation);
      if (commandId === null) {
        if (
          expectedCommandId &&
          JSON.parse(storage?.getItem(key) ?? "null")?.command_id !==
            expectedCommandId
        )
          return;
        storage?.removeItem(key);
      } else storage?.setItem(key, JSON.stringify({ command_id: commandId }));
    } catch {
      /* Never turn a saved result into an error because storage is unavailable. */
    }
  };
  const notify = () => {
    for (const listener of listeners) {
      try {
        listener();
      } catch {
        /* Observers cannot alter an acknowledged save. */
      }
    }
  };
  function update(record: Pending, values: Partial<TaskCommandView>) {
    if (!current(record)) return;
    record.view = Object.freeze({ ...record.view, ...values });
    notify();
  }
  function stopPoll(record: Pending) {
    record.poll?.abort();
    record.poll = null;
  }
  function resolve(
    record: Pending,
    taskId: string,
    task: TaskDetail | null,
    requiresRefetch: boolean,
  ) {
    if (!current(record)) return;
    stopPoll(record);
    record.payload = null;
    record.uncertain = false;
    hint(record.operation, null, record.commandId);
    update(record, {
      phase: "committed",
      taskId,
      message: "Saved.",
      referenceId: null,
      canRetry: false,
      canAbandon: false,
      checking: false,
    });
    if (!current(record)) return;
    try {
      onResolved(
        Object.freeze({
          operation: record.operation,
          commandId: record.commandId,
          taskId,
          task,
          requiresRefetch,
        }),
      );
    } catch {
      /* The durable server result remains committed even if a UI observer fails. */
    }
  }
  function makeRecord(
    operation: TaskMutationOperation,
    commandId: string,
    payload: Pending["payload"],
    targetId: string | null,
    hydrated: boolean,
  ): Pending {
    return {
      operation,
      commandId,
      payload,
      targetId,
      uncertain: hydrated,
      poll: null,
      check: null,
      view: Object.freeze({
        operation,
        commandId,
        phase: hydrated ? "unknown" : "sending",
        taskId: targetId,
        referenceId: null,
        message: hydrated ? "Save outcome unknown." : "Saving…",
        canRetry: false,
        canAbandon: hydrated,
        checking: false,
      }),
    };
  }

  // Recovery hints are not authorizations or facts about whether a save happened.
  if (active())
    for (const operation of operations) {
      try {
        const raw = storage?.getItem(
          taskCommandHintKey(client.scope, operation),
        );
        if (!raw) continue;
        const value: unknown = raw.length <= 100 ? JSON.parse(raw) : null;
        if (
          !isRecord(value) ||
          Object.keys(value).length !== 1 ||
          !isTaskCommandId(value.command_id)
        ) {
          hint(operation, null);
          continue;
        }
        pending.set(
          operation,
          makeRecord(operation, value.command_id, null, null, true),
        );
      } catch {
        hint(operation, null);
      }
    }

  async function check(
    operation: TaskMutationOperation,
  ): Promise<TaskCommandView | null> {
    const record = pending.get(operation);
    if (!record || !current(record)) return null;
    if (
      record.view.phase === "committed" ||
      record.view.phase === "rejected" ||
      record.view.phase === "sending"
    )
      return record.view;
    if (record.check) return record.check;
    // A checking notification may reenter before the promise is assigned.
    if (record.view.checking) return record.view;
    update(record, { checking: true });
    record.check = (async () => {
      try {
        const receipt = await client.readCommand(record.commandId);
        if (
          !current(record) ||
          record.view.phase === "sending" ||
          record.view.phase === "committed"
        )
          return record.view;
        if (receipt.state === "committed") {
          if (
            receipt.command_id !== record.commandId ||
            receipt.operation_id !== operation ||
            (record.targetId !== null && receipt.task_id !== record.targetId)
          ) {
            record.uncertain = true;
            update(record, {
              phase: "unknown",
              message: "Save outcome unknown.",
              canRetry: record.payload !== null,
              canAbandon: true,
            });
          } else resolve(record, receipt.task_id, receipt.response, true);
        }
        // not_observed is deliberately not a transition to failure or permission to use a new key.
      } catch (error) {
        if (
          current(record) &&
          error instanceof TaskApiError &&
          error.referenceId
        )
          update(record, { referenceId: error.referenceId });
      } finally {
        record.check = null;
        if (current(record)) update(record, { checking: false });
      }
      return current(record) ? record.view : null;
    })();
    return record.check;
  }

  function poll(record: Pending) {
    stopPoll(record);
    const controller = new AbortController();
    record.poll = controller;
    void (async () => {
      // Delays are measured from the unknown outcome:0.5s,1.5s,5s.
      const started = Date.now();
      for (const at of [500, 1500, 5000]) {
        await sleep(
          Math.max(0, at - (Date.now() - started)),
          controller.signal,
        );
        if (
          controller.signal.aborted ||
          !current(record) ||
          record.view.phase !== "unknown"
        )
          return;
        await check(record.operation);
      }
    })().catch(() => {
      /* Disposal/settlement cancels only receipt polling, never a server mutation. */
    });
  }

  async function dispatch(
    record: Pending,
    options: TaskCommandOptions,
    firstAttempt = false,
  ): Promise<TaskWriteResult | null> {
    const priorView = record.view;
    let started = false;
    try {
      if (
        !attemptCurrent(options) ||
        !current(record) ||
        record.payload === null
      )
        throw new TaskApiError("scope_changed", "not_sent");
      stopPoll(record);
      update(record, {
        phase: "sending",
        message: "Saving…",
        canRetry: false,
        canAbandon: false,
        checking: false,
      });
      // Both the assignment observer and sending subscribers can retire this caller
      // while a sibling keeps the shared client alive. Predicates themselves may reenter.
      if (
        !attemptCurrent(options) ||
        !current(record) ||
        record.payload === null
      )
        throw new TaskApiError("scope_changed", "not_sent");
      started = true;
      const result =
        record.operation === createOperation
          ? await client.createTask(record.payload as TaskCreate, {
              commandId: record.commandId,
            })
          : await client.patchTask(record.targetId!, record.payload, {
              commandId: record.commandId,
            });
      if (!current(record)) return null;
      resolve(
        record,
        result.task.id,
        result.task,
        result.requiresRefetch || record.uncertain,
      );
      return result;
    } catch (error) {
      const failure =
        error instanceof TaskApiError
          ? error
          : new TaskApiError("transport_error", "unknown");
      if (!started) {
        if (firstAttempt) {
          // Only a newly allocated command is settled by this known no-send.
          hint(record.operation, null, record.commandId);
          record.payload = null;
          update(record, {
            phase: "rejected",
            message: failure.message,
            referenceId: null,
            canRetry: false,
            canAbandon: false,
            checking: false,
          });
        } else if (current(record)) {
          // A denied retry says nothing new about the original command. Preserve
          // both unknown and known-retryable state, original payload and hint.
          update(record, priorView);
          if (current(record) && record.view.phase === "unknown") poll(record);
        }
        throw failure;
      }
      if (!current(record)) return null;
      if (
        failure.attemptOutcome === "committed" &&
        failure.committedTaskId &&
        (record.targetId === null ||
          record.targetId === failure.committedTaskId)
      ) {
        resolve(record, failure.committedTaskId, null, true);
        return null;
      }
      // A later attempt's rollback/no-send/denial says nothing about an earlier unknown attempt.
      record.uncertain ||=
        failure.attemptOutcome === "unknown" ||
        failure.attemptOutcome === "committed";
      if (record.uncertain) {
        update(record, {
          phase: "unknown",
          message: "Save outcome unknown.",
          referenceId: failure.referenceId ?? record.view.referenceId,
          canRetry: record.payload !== null,
          canAbandon: true,
        });
        poll(record);
      } else if (
        failure.code === "command_busy" ||
        failure.code === "task_domain_unavailable"
      ) {
        update(record, {
          phase: "retryable",
          message: failure.message,
          referenceId: failure.referenceId,
          canRetry: true,
          canAbandon: true,
        });
      } else {
        hint(record.operation, null, record.commandId);
        record.payload = null;
        update(record, {
          phase: "rejected",
          message: failure.message,
          referenceId: failure.referenceId,
          canRetry: false,
          canAbandon: false,
        });
      }
      throw failure;
    }
  }

  async function submit(
    operation: TaskMutationOperation,
    value: unknown,
    targetId: string | null,
    inputOptions?: TaskCommandOptions,
  ): Promise<TaskWriteResult | null> {
    const options = captureAttempt(inputOptions);
    if (!attemptCurrent(options) || !active())
      throw new TaskApiError("scope_changed", "not_sent");
    const previous = pending.get(operation);
    if (previous && !["committed", "rejected"].includes(previous.view.phase))
      throw new Error(
        "Resolve or explicitly abandon the pending save before starting another.",
      );
    let payload: Pending["payload"];
    try {
      payload =
        operation === createOperation
          ? captureTaskInput("create", value)
          : captureTaskInput("patch", value);
    } catch {
      throw new TaskApiError("invalid_input", "not_sent");
    }
    if (operation === patchOperation && !isTaskUuid(targetId))
      throw new TaskApiError("invalid_input", "not_sent");
    let commandId: string;
    try {
      commandId = randomUUID();
    } catch {
      throw new TaskApiError("invalid_input", "not_sent");
    }
    if (!isTaskCommandId(commandId))
      throw new TaskApiError("invalid_input", "not_sent");
    const record = makeRecord(operation, commandId, payload, targetId, false);
    pending.set(operation, record);
    hint(operation, commandId);
    if (attemptCurrent(options) && current(record))
      assigned(
        options,
        Object.freeze({ operation, commandId, taskId: targetId }),
      );
    return dispatch(record, options, true);
  }
  return Object.freeze({
    create: (payload: TaskCreate, options?: TaskCommandOptions) =>
      submit(createOperation, payload, null, options),
    patch: (taskId: string, payload: TaskPatch, options?: TaskCommandOptions) =>
      submit(patchOperation, payload, taskId, options),
    check,
    /** Hydration only queries receipts; it can never replay a missing payload. */
    async recover() {
      await Promise.all(
        operations.map(async (operation) => {
          await check(operation);
          const record = pending.get(operation);
          if (record && current(record) && record.view.phase === "unknown")
            poll(record);
        }),
      );
    },
    async retry(
      operation: TaskMutationOperation,
      inputOptions?: TaskCommandOptions,
    ) {
      const options = captureAttempt(inputOptions);
      const record = pending.get(operation);
      if (
        !record ||
        !current(record) ||
        !record.view.canRetry ||
        record.payload === null
      )
        throw new Error("The original save content is unavailable for retry.");
      return dispatch(record, options);
    },
    abandon(operation: TaskMutationOperation) {
      const record = pending.get(operation);
      if (!record || !current(record) || !record.view.canAbandon) return false;
      stopPoll(record);
      record.payload = null;
      pending.delete(operation);
      hint(operation, null, record.commandId);
      notify();
      return true;
    },
    getSnapshot: (operation: TaskMutationOperation): TaskCommandView | null =>
      active() ? (pending.get(operation)?.view ?? null) : null,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    dispose({ clearHints = false }: { clearHints?: boolean } = {}) {
      const owned = ownsScope();
      disposed = true;
      for (const record of pending.values()) {
        stopPoll(record);
        record.payload = null;
      }
      pending.clear();
      if (clearHints && owned)
        clearTaskCommandHints(storage, client.scope.accountUserId);
      if (owned) recoveryOwners.delete(ownerKey);
      listeners.clear();
    },
  });
}

export type TaskCommandRecovery = ReturnType<typeof createTaskCommandRecovery>;
