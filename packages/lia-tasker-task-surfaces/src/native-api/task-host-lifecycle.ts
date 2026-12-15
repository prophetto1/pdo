import {
  createTaskApiClient,
  TaskApiError,
  type TaskApiClient,
  type TaskClientScope,
} from "./task-api-client";
import { collectTaskActivity, collectTaskBoard } from "./task-api-collections";
import {
  clearTaskCommandHints,
  captureTaskCommandOptions,
  createTaskCommandRecovery,
  type TaskCommandRecovery,
  type TaskCommandResolution,
  type TaskCommandOptions,
} from "./task-command-recovery";
import {
  assertTaskCommand,
  createTaskIntentQueue,
  type TaskIntentQueue,
} from "./task-intent-queue";
import type {
  TaskBoardQuery,
  TaskCreate,
  TaskMutationOperation,
  TaskPatch,
} from "./task-api-validation";

type HintStorage = Parameters<typeof clearTaskCommandHints>[0];
type AccountSource = {
  getSnapshot: () => string | null;
  /**
   * Deliver each transition's captured identity, not a notification that rereads mutable
   * query.state. QueryObserver reentry can replace B with A before B's cache event fires.
   * A QueryCache adapter must use success.action.data / setState.action.state.data and
   * removal, ignoring partial state updates without data; the getter is a separate fence.
   */
  subscribe: (listener: (identity: string | null) => void) => () => void;
};
type Entry = {
  base: string;
  scope: TaskClientScope;
  generation: number;
  references: number;
  retired: boolean;
  hydrationScheduled: boolean;
  client: TaskApiClient;
  recovery: TaskCommandRecovery;
  queue: TaskIntentQueue;
  listeners: Set<(value: TaskCommandResolution) => void>;
  releases: Set<() => void>;
};
type ReadOptions = { signal?: AbortSignal };
export type TaskHostLifecycleSnapshot = Readonly<{
  generation: number;
  available: boolean;
  accountUserId: string | null;
}>;

/**
 * Imperative application resource owner. Create/acquire from committed lifecycle code,
 * never React render/useMemo/useState initializers. This module mounts no UI by itself.
 */
export function createTaskHostRegistry({
  account,
  storage,
  onUnauthorized,
  onResolved: onScopeResolved,
  registerFence,
  fetch: fetcher,
}: {
  account: AccountSource;
  storage: HintStorage;
  onUnauthorized: () => void;
  onResolved?: (scope: TaskClientScope, value: TaskCommandResolution) => void;
  registerFence?: (fence: () => void) => () => void;
  fetch?: typeof fetch;
}) {
  const entries = new Map<string, Entry>();
  let disposed = false;
  let generation = 0;
  let resetBlocked = false;
  let resetTicket = 0;
  let identityTransitionDepth = 0;
  let accountEventDepth = 0;
  const lifecycleListeners = new Set<() => void>();
  const readAccount = () => {
    try {
      const identity = account.getSnapshot();
      return typeof identity === "string" ? identity : null;
    } catch {
      return null;
    }
  };
  let observedAccount = readAccount();
  let lifecycle: TaskHostLifecycleSnapshot = Object.freeze({
    generation,
    available: true,
    accountUserId: observedAccount,
  });
  function publishLifecycle() {
    const available =
      !disposed &&
      !resetBlocked &&
      identityTransitionDepth === 0 &&
      accountEventDepth === 0;
    if (
      lifecycle.generation === generation &&
      lifecycle.available === available &&
      lifecycle.accountUserId === observedAccount
    )
      return;
    lifecycle = Object.freeze({
      generation,
      available,
      accountUserId: observedAccount,
    });
    for (const listener of [...lifecycleListeners]) {
      try {
        listener();
      } catch {
        /* Observers cannot preserve authority or change a save. */
      }
    }
  }
  const keyOf = (scope: TaskClientScope) =>
    JSON.stringify([
      scope.accountUserId,
      scope.organizationPublicId,
      scope.projectPublicId,
    ]);

  function retire(entry: Entry) {
    if (entry.retired) return;
    entry.retired = true;
    if (entries.get(keyOf(entry.scope)) === entry)
      entries.delete(keyOf(entry.scope));
    // Mark invalid before aborting any requests or notifying cancellation observers.
    entry.queue.dispose();
    entry.recovery.dispose();
    entry.client.dispose();
    for (const release of [...entry.releases]) release();
    entry.releases.clear();
    entry.listeners.clear();
  }
  function retireAll() {
    generation++;
    // Publish invalidity before abort/queue callbacks can reenter React or the cache.
    publishLifecycle();
    for (const entry of [...entries.values()]) retire(entry);
  }
  function observeAccount(next = readAccount()) {
    if (disposed) return;
    if (next === observedAccount) return;
    const previous = observedAccount;
    observedAccount = next;
    identityTransitionDepth++;
    try {
      retireAll();
      // A page reload starts without account data. Preserve that account's recoverable hint.
      if (previous !== null) clearTaskCommandHints(storage, previous);
    } finally {
      identityTransitionDepth--;
      if (accountEventDepth === 0) publishLifecycle();
    }
  }
  function isEntryCurrent(entry: Entry) {
    observeAccount();
    return (
      !disposed &&
      !resetBlocked &&
      identityTransitionDepth === 0 &&
      accountEventDepth === 0 &&
      !entry.retired &&
      entry.references > 0 &&
      entry.generation === generation &&
      observedAccount === entry.scope.accountUserId
    );
  }
  function fence() {
    if (disposed) return;
    resetBlocked = true;
    const ticket = ++resetTicket;
    retireAll();
    clearTaskCommandHints(storage);
    queueMicrotask(() => {
      if (disposed || resetTicket !== ticket) return;
      observeAccount();
      resetBlocked = false;
      publishLifecycle();
    });
  }

  // Snapshot -> subscribe -> recheck: normal QueryClient auth refetch may bypass resetClientState.
  const unsubscribeAccount = account.subscribe((identity) => {
    accountEventDepth++;
    try {
      observeAccount(typeof identity === "string" ? identity : null);
      observeAccount();
    } finally {
      accountEventDepth--;
      publishLifecycle();
    }
  });
  const unregisterFence = registerFence?.(fence);
  observeAccount();

  function acquire(scope: TaskClientScope, baseUrl: string) {
    observeAccount();
    if (
      disposed ||
      resetBlocked ||
      identityTransitionDepth !== 0 ||
      accountEventDepth !== 0 ||
      observedAccount !== scope.accountUserId
    ) {
      throw new TaskApiError("scope_changed", "not_sent");
    }
    let base: string;
    try {
      base = new URL(
        baseUrl,
        typeof window === "undefined" ? undefined : window.location.origin,
      ).href.replace(/\/+$/, "");
    } catch {
      throw new TaskApiError("invalid_input", "not_sent");
    }
    const key = keyOf(scope);
    let entry = entries.get(key);
    if (entry && entry.base !== base) {
      throw new Error(
        "Tasks already have a live API base for this account and project.",
      );
    }
    if (!entry) {
      // Set the identity/reference state before recovery tests its owner's currentness.
      const candidate = {
        base,
        scope: Object.freeze({ ...scope }),
        generation,
        references: 1,
        retired: false,
        hydrationScheduled: false,
        listeners: new Set<(value: TaskCommandResolution) => void>(),
        releases: new Set<() => void>(),
      } as Entry;
      const client = createTaskApiClient({
        baseUrl: base,
        scope: candidate.scope,
        isCurrent: () => isEntryCurrent(candidate),
        onUnauthorized,
        fetch: fetcher,
      });
      candidate.client = client;
      try {
        candidate.recovery = createTaskCommandRecovery({
          client,
          storage,
          onResolved: (value) => {
            candidate.queue.recordResolution(value);
            if (!isEntryCurrent(candidate)) return;
            try {
              onScopeResolved?.(candidate.scope, value);
            } catch {
              /* Cache reconciliation is separate from the acknowledged save. */
            }
            if (!isEntryCurrent(candidate)) return;
            // Recovery has already recorded the result before observers can reenter.
            for (const listener of [...candidate.listeners]) {
              try {
                listener(value);
              } catch {
                /* Persistence does not depend on observers. */
              }
            }
          },
        });
        candidate.queue = createTaskIntentQueue(candidate.recovery, () =>
          isEntryCurrent(candidate),
        );
        if (!isEntryCurrent(candidate)) {
          throw new TaskApiError("scope_changed", "not_sent");
        }
      } catch (error) {
        candidate.retired = true;
        candidate.queue?.dispose();
        candidate.recovery?.dispose();
        client.dispose();
        throw error;
      }
      entries.set(key, candidate);
      entry = candidate;
    } else {
      entry.references++;
    }
    const owned = entry;
    let released = false;
    const cancellation = new AbortController();
    const subscriptions = new Set<() => void>();
    const current = () => !released && isEntryCurrent(owned);
    function assertCurrent(
      outcome: "none" | "not_sent" | "committed" = "not_sent",
    ) {
      if (!current()) throw new TaskApiError("scope_changed", outcome);
    }
    function release() {
      if (released) return;
      released = true;
      owned.references--;
      owned.releases.delete(release);
      for (const unsubscribe of subscriptions) unsubscribe();
      subscriptions.clear();
      cancellation.abort();
      if (owned.references === 0)
        queueMicrotask(() => {
          if (owned.references === 0) retire(owned);
        });
    }
    owned.releases.add(release);
    const admission = { isCurrent: current, signal: cancellation.signal };
    function invocation(options?: TaskCommandOptions) {
      const captured = captureTaskCommandOptions(options);
      return {
        signal: cancellation.signal,
        onCommand: captured.onCommand,
        // A predicate may itself retire this lease. Check the lease after it runs.
        isCurrent: () =>
          (!captured.isCurrent || captured.isCurrent() === true) && current(),
      };
    }
    async function read<T>(
      run: (signal: AbortSignal) => Promise<T>,
      options?: ReadOptions,
    ) {
      assertCurrent("none");
      const signal = options?.signal
        ? AbortSignal.any([cancellation.signal, options.signal])
        : cancellation.signal;
      const value = await run(signal);
      assertCurrent("none");
      if (signal.aborted) throw new TaskApiError("scope_changed", "none");
      return value;
    }
    async function write(run: () => Promise<TaskCommandResolution>) {
      assertCurrent();
      const value = await run();
      assertCurrent("committed");
      return value;
    }
    function subscribe(listener: () => void) {
      assertCurrent();
      const stop = owned.recovery.subscribe(() => {
        if (current()) listener();
      });
      const unsubscribe = () => {
        stop();
        subscriptions.delete(unsubscribe);
      };
      subscriptions.add(unsubscribe);
      return unsubscribe;
    }
    function onResolved(listener: (value: TaskCommandResolution) => void) {
      assertCurrent();
      const guarded = (value: TaskCommandResolution) => {
        if (current()) listener(value);
      };
      owned.listeners.add(guarded);
      const unsubscribe = () => {
        owned.listeners.delete(guarded);
        subscriptions.delete(unsubscribe);
      };
      subscriptions.add(unsubscribe);
      return unsubscribe;
    }
    function assertCommand(
      operation: TaskMutationOperation,
      commandId: string,
    ) {
      assertCurrent();
      assertTaskCommand(owned.recovery, operation, commandId);
    }
    const lease = Object.freeze({
      scope: owned.scope,
      isCurrent: current,
      readBoard: (
        filters: Omit<TaskBoardQuery, "page" | "limit"> = {},
        options?: ReadOptions,
      ) =>
        read(
          (signal) => collectTaskBoard(owned.client, filters, signal),
          options,
        ),
      readTask: (taskId: string, options?: ReadOptions) =>
        read((signal) => owned.client.readTask(taskId, { signal }), options),
      readActivity: (taskId: string, options?: ReadOptions) =>
        read(
          (signal) => collectTaskActivity(owned.client, taskId, signal),
          options,
        ),
      create: (payload: TaskCreate, options?: TaskCommandOptions) =>
        write(() => owned.queue.create(payload, invocation(options))),
      patch: (
        taskId: string,
        payload: TaskPatch,
        options?: TaskCommandOptions,
      ) => write(() => owned.queue.patch(taskId, payload, invocation(options))),
      retry: (operation: TaskMutationOperation, commandId: string) =>
        write(() => {
          assertCommand(operation, commandId);
          return owned.queue.retry(operation, commandId, admission);
        }),
      async check(operation: TaskMutationOperation, commandId: string) {
        assertCommand(operation, commandId);
        const result = await owned.recovery.check(operation);
        assertCommand(operation, commandId);
        return result;
      },
      abandon(operation: TaskMutationOperation, commandId: string) {
        assertCommand(operation, commandId);
        return owned.recovery.abandon(operation);
      },
      getSnapshot: (operation: TaskMutationOperation) =>
        current() ? owned.recovery.getSnapshot(operation) : null,
      subscribe,
      onResolved,
      release,
    });
    // Read-only hydration; duplicate reacquisition does not restart an existing live controller.
    if (!owned.hydrationScheduled) {
      owned.hydrationScheduled = true;
      queueMicrotask(() => {
        if (isEntryCurrent(owned))
          void owned.recovery.recover().catch(() => undefined);
        else owned.hydrationScheduled = false;
      });
    }
    return lease;
  }
  return Object.freeze({
    acquire,
    getLifecycleSnapshot: () => lifecycle,
    subscribeLifecycle(listener: () => void) {
      if (!disposed) lifecycleListeners.add(listener);
      return () => {
        lifecycleListeners.delete(listener);
      };
    },
    dispose({ preserveHints = false }: { preserveHints?: boolean } = {}) {
      if (disposed) return;
      disposed = true;
      try {
        retireAll();
        if (!preserveHints) clearTaskCommandHints(storage);
      } finally {
        try {
          unsubscribeAccount();
        } finally {
          unregisterFence?.();
          lifecycleListeners.clear();
        }
      }
    },
  });
}

export type TaskHostRegistry = ReturnType<typeof createTaskHostRegistry>;
export type TaskHostLease = ReturnType<TaskHostRegistry["acquire"]>;
