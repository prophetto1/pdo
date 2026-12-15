import type { QueryClient, QueryKey } from "@tanstack/react-query";
import { TaskApiError, type TaskClientScope } from "./task-api-client";
import {
  createTaskHostRegistry,
  type TaskHostLease,
} from "./task-host-lifecycle";
import {
  captureBoardQuery,
  isTaskUuid,
  type TaskBoardQuery,
} from "./task-api-validation";

type HintStorage = Parameters<typeof createTaskHostRegistry>[0]["storage"];
export type TaskQueryHostOptions = {
  baseUrl: string;
  storage: HintStorage;
  accountQueryKey: QueryKey;
  registerFence?: Parameters<typeof createTaskHostRegistry>[0]["registerFence"];
  onUnauthorized: () => void;
  fetch?: typeof fetch;
};
type BoardFilters = Omit<TaskBoardQuery, "page" | "limit">;
type ReadContext = { signal?: AbortSignal };

export const nativeTaskQueryRoot = Object.freeze(["lia-native-tasks"] as const);
export const nativeTaskScopeKey = (scope: TaskClientScope) =>
  Object.freeze([
    ...nativeTaskQueryRoot,
    scope.accountUserId,
    scope.organizationPublicId,
    scope.projectPublicId,
  ] as const);

function accountIdentity(value: unknown): string | null {
  try {
    if (!value || typeof value !== "object" || !("user" in value)) return null;
    const user = value.user;
    if (!user || typeof user !== "object" || !("id" in user)) return null;
    return isTaskUuid(user.id) ? user.id : null;
  } catch {
    return null;
  }
}

/** Captured action data is essential: QueryObservers run before QueryCache listeners. */
export function taskAccountSource(queryClient: QueryClient, key: QueryKey) {
  return {
    getSnapshot: () => accountIdentity(queryClient.getQueryData(key)),
    subscribe(listener: (identity: string | null) => void) {
      return queryClient.getQueryCache().subscribe((event) => {
        if (
          event.query.queryKey.length !== key.length ||
          !event.query.queryKey.every(
            (part: unknown, i: number) => part === key[i],
          )
        )
          return;
        if (event.type === "removed") listener(null);
        if (event.type !== "updated") return;
        if (event.action.type === "success")
          listener(accountIdentity(event.action.data));
        else if (
          event.action.type === "setState" &&
          Object.hasOwn(event.action.state, "data")
        ) {
          listener(accountIdentity(event.action.state.data));
        }
      });
    },
  };
}

function normalizedBase(base: string) {
  try {
    return new URL(
      base,
      typeof window === "undefined" ? undefined : window.location.origin,
    ).href.replace(/\/+$/, "");
  } catch {
    throw new TaskApiError("invalid_input", "not_sent");
  }
}

/** Imperative resource. The React adapter retains it only from committed effects. */
export function createTaskQueryHost(
  queryClient: QueryClient,
  options: TaskQueryHostOptions,
) {
  const baseUrl = normalizedBase(options.baseUrl);
  const ownerEpoch = crypto.randomUUID();
  let disposed = false;
  type ScopeEntry = {
    reader: TaskHostLease;
    references: number;
    retired: boolean;
    commands: Set<TaskHostLease>;
    queries: ReturnType<typeof createQueries>;
  };
  const scopes = new Map<string, ScopeEntry>();
  const registry = createTaskHostRegistry({
    account: taskAccountSource(queryClient, options.accountQueryKey),
    storage: options.storage,
    fetch: options.fetch,
    registerFence: options.registerFence,
    onUnauthorized() {
      options.onUnauthorized();
    },
    onResolved(scope) {
      // A receipt can contain historical state. Refresh current reads; never cache that body.
      void queryClient
        .invalidateQueries({ queryKey: nativeTaskScopeKey(scope) })
        .catch(() => undefined);
    },
  });

  function retireScope(entry: ScopeEntry) {
    if (entry.retired) return;
    entry.retired = true;
    entry.reader.release();
    for (const command of entry.commands) command.release();
    entry.commands.clear();
  }
  const stopLifecycle = registry.subscribeLifecycle(() => {
    if (registry.getLifecycleSnapshot().available) return;
    for (const entry of scopes.values()) retireScope(entry);
    scopes.clear();
    queryClient.removeQueries({ queryKey: nativeTaskQueryRoot });
  });

  function createQueries(scope: TaskClientScope, current: () => ScopeEntry) {
    // A fresh authority generation or origin cannot reuse old data even if a foreign
    // QueryCache observer throws during best-effort removal of multiple old queries.
    const prefix = Object.freeze([
      ...nativeTaskScopeKey(scope),
      baseUrl,
      ownerEpoch,
      registry.getLifecycleSnapshot().generation,
    ] as const);
    const read = async <T>(
      run: (reader: TaskHostLease) => Promise<T>,
    ): Promise<T> => {
      const entry = current();
      const result = await run(entry.reader);
      if (current() !== entry) throw new TaskApiError("scope_changed", "none");
      return result;
    };
    return Object.freeze({
      prefix,
      board(filters: BoardFilters = {}) {
        if (Object.hasOwn(filters, "page") || Object.hasOwn(filters, "limit")) {
          throw new TaskApiError("invalid_input", "not_sent");
        }
        const captured = captureBoardQuery(filters);
        return {
          queryKey: Object.freeze([...prefix, "board", captured] as const),
          queryFn: ({ signal }: ReadContext) =>
            read((reader) => reader.readBoard(captured, { signal })),
          retry: false as const,
        };
      },
      task(taskId: string) {
        return {
          queryKey: Object.freeze([...prefix, "task", taskId] as const),
          queryFn: ({ signal }: ReadContext) =>
            read((reader) => reader.readTask(taskId, { signal })),
          retry: false as const,
        };
      },
      activity(taskId: string) {
        return {
          queryKey: Object.freeze([...prefix, "activity", taskId] as const),
          queryFn: ({ signal }: ReadContext) =>
            read((reader) => reader.readActivity(taskId, { signal })),
          retry: false as const,
        };
      },
    });
  }

  function acquire(input: TaskClientScope) {
    if (disposed) throw new TaskApiError("scope_changed", "not_sent");
    const scope = Object.freeze({ ...input });
    const key = JSON.stringify(nativeTaskScopeKey(scope));
    let entry = scopes.get(key);
    if (!entry || entry.retired || !entry.reader.isCurrent()) {
      if (entry) retireScope(entry);
      const reader = registry.acquire(scope, baseUrl);
      const candidate = {
        reader,
        references: 0,
        retired: false,
        commands: new Set<TaskHostLease>(),
      } as ScopeEntry;
      candidate.queries = createQueries(scope, () => {
        if (
          disposed ||
          candidate.retired ||
          candidate.references === 0 ||
          !reader.isCurrent()
        ) {
          throw new TaskApiError("scope_changed", "none");
        }
        return candidate;
      });
      entry = candidate;
      scopes.set(key, entry);
    }
    const owned = entry;
    let command: TaskHostLease;
    try {
      command = registry.acquire(scope, baseUrl);
    } catch (error) {
      if (owned.references === 0) {
        retireScope(owned);
        if (scopes.get(key) === owned) scopes.delete(key);
      }
      throw error;
    }
    owned.references++;
    owned.commands.add(command);
    let released = false;
    return Object.freeze({
      scope,
      apiBaseUrl: baseUrl,
      queries: owned.queries,
      commands: command,
      refreshReads() {
        if (!command.isCurrent()) return;
        const prefix = owned.queries.prefix;
        const reads = {
          queryKey: prefix,
          predicate: (query: { queryKey: readonly unknown[] }) =>
            ["board", "task", "activity"].includes(String(query.queryKey[prefix.length])),
        };
        // A first read already in flight can predate the event and finish later.
        void queryClient.cancelQueries(reads).then(() => {
          if (command.isCurrent()) return queryClient.invalidateQueries(reads);
        }).catch(() => undefined);
      },
      release() {
        if (released) return;
        released = true;
        command.release();
        owned.commands.delete(command);
        owned.references--;
        if (owned.references === 0)
          queueMicrotask(() => {
            if (owned.references !== 0) return;
            retireScope(owned);
            if (scopes.get(key) === owned) scopes.delete(key);
          });
      },
    });
  }
  return Object.freeze({
    acquire,
    getSnapshot: registry.getLifecycleSnapshot,
    subscribe: registry.subscribeLifecycle,
    dispose() {
      if (disposed) return;
      disposed = true;
      try {
        for (const entry of scopes.values()) retireScope(entry);
      } finally {
        scopes.clear();
        try {
          // QueryCache observers can throw after removing only part of this namespace.
          // A unique owner epoch also prevents any remaining entry from being reused.
          queryClient.removeQueries({ queryKey: nativeTaskQueryRoot });
        } catch {
          /* Cache eviction cannot strand authority or escape teardown microtasks. */
        } finally {
          try {
            registry.dispose({ preserveHints: true });
          } finally {
            stopLifecycle();
          }
        }
      }
    },
  });
}
export type TaskQueryHost = ReturnType<typeof createTaskQueryHost>;
export type NativeTaskScopeBinding = ReturnType<TaskQueryHost["acquire"]>;

type SharedOwner = {
  host: TaskQueryHost;
  options: TaskQueryHostOptions;
  references: number;
};
const owners = new WeakMap<QueryClient, SharedOwner>();
export function retainTaskQueryHost(
  queryClient: QueryClient,
  input: TaskQueryHostOptions,
) {
  const options = { ...input, baseUrl: normalizedBase(input.baseUrl) };
  let owner = owners.get(queryClient);
  const matches = (candidate: SharedOwner) =>
    candidate.options.baseUrl === options.baseUrl &&
    candidate.options.storage === options.storage &&
    candidate.options.fetch === options.fetch &&
    candidate.options.onUnauthorized === options.onUnauthorized &&
    candidate.options.registerFence === options.registerFence &&
    candidate.options.accountQueryKey === options.accountQueryKey;
  if (owner && !matches(owner)) {
    if (owner.references > 0)
      throw new Error(
        "Tasks already have a different live application binding.",
      );
    owner.host.dispose();
    owners.delete(queryClient);
    owner = undefined;
  }
  if (!owner) {
    owner = {
      host: createTaskQueryHost(queryClient, options),
      options,
      references: 0,
    };
    owners.set(queryClient, owner);
  }
  const retained = owner;
  retained.references++;
  let released = false;
  return Object.freeze({
    host: retained.host,
    release() {
      if (released) return;
      released = true;
      retained.references--;
      if (retained.references === 0)
        queueMicrotask(() => {
          if (retained.references !== 0 || owners.get(queryClient) !== retained)
            return;
          owners.delete(queryClient);
          retained.host.dispose();
        });
    },
  });
}
