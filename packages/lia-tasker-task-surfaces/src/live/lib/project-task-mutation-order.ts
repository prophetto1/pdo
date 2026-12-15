import {
  projectTaskQueryKey,
  type ProjectTaskScope,
} from "./project-task-query";

type ActiveProjectTaskMutation = {
  readonly controller: AbortController;
  readonly revision: number;
};

type ProjectTaskMutationState = {
  completed: boolean;
  readonly predecessor: Promise<void>;
  readonly release: () => void;
  readonly scopeKey: string;
  started: boolean;
  readonly tail: Promise<void>;
};

type ProjectTaskConvergenceState = {
  readonly predecessor: Promise<void>;
  readonly release: () => void;
  readonly scopeKey: string;
  readonly tail: Promise<void>;
};

type ProjectTaskQueryClient = {
  cancelQueries(filters: {
    queryKey: readonly unknown[];
    exact: true;
  }): Promise<unknown>;
  refetchQueries(filters: {
    queryKey: readonly unknown[];
    exact: true;
    type: "all";
  }): Promise<unknown>;
};

export type ProjectTaskMutationToken = {
  readonly controller: AbortController;
  readonly revision: number;
  readonly signal: AbortSignal;
  readonly taskKeys: readonly string[];
};

const activeMutationByTask = new Map<string, ActiveProjectTaskMutation>();
const mutationStateByToken = new WeakMap<
  ProjectTaskMutationToken,
  ProjectTaskMutationState
>();
const convergenceTailByScope = new Map<string, Promise<void>>();
const mutationTailByTask = new Map<string, Promise<void>>();
const mutationTailsByScope = new Map<string, Set<Promise<void>>>();
let nextMutationRevision = 0;

function projectTaskScopeKey(scope: ProjectTaskScope): string {
  return JSON.stringify([
    scope.organizationPublicId,
    scope.projectPublicId,
  ]);
}

function projectTaskMutationKey(
  scope: ProjectTaskScope,
  taskId: string,
): string {
  return JSON.stringify([
    scope.organizationPublicId,
    scope.projectPublicId,
    taskId,
  ]);
}

export function beginProjectTaskMutation(
  scope: ProjectTaskScope,
  taskIds: readonly string[],
): ProjectTaskMutationToken {
  if (!scope.organizationPublicId || !scope.projectPublicId) {
    throw new Error("Task mutation scope is incomplete.");
  }

  const uniqueTaskIds = [...new Set(taskIds)].filter(
    (taskId) => typeof taskId === "string" && taskId.length > 0,
  );
  if (uniqueTaskIds.length === 0) {
    throw new Error("Task mutation requires at least one task ID.");
  }

  const taskKeys = uniqueTaskIds.map((taskId) =>
    projectTaskMutationKey(scope, taskId),
  );
  const scopeKey = projectTaskScopeKey(scope);
  const controller = new AbortController();
  const revision = ++nextMutationRevision;
  for (const taskKey of taskKeys) {
    activeMutationByTask.set(taskKey, { controller, revision });
  }

  const predecessorTails = taskKeys
    .map((taskKey) => mutationTailByTask.get(taskKey))
    .filter((tail): tail is Promise<void> => tail !== undefined);
  const convergenceTail = convergenceTailByScope.get(scopeKey);
  if (convergenceTail) predecessorTails.push(convergenceTail);
  const predecessor = Promise.all(
    [...new Set(predecessorTails)].map((tail) =>
      tail.catch(() => undefined),
    ),
  ).then(() => undefined);
  let release: () => void = () => {};
  const completion = new Promise<void>((resolve) => {
    release = resolve;
  });
  const tail = predecessor.then(() => completion);

  const token = Object.freeze({
    controller,
    revision,
    signal: controller.signal,
    taskKeys: Object.freeze(taskKeys),
  });
  mutationStateByToken.set(token, {
    completed: false,
    predecessor,
    release,
    scopeKey,
    started: false,
    tail,
  });
  for (const taskKey of taskKeys) mutationTailByTask.set(taskKey, tail);
  const scopeTails = mutationTailsByScope.get(scopeKey) ?? new Set();
  scopeTails.add(tail);
  mutationTailsByScope.set(scopeKey, scopeTails);
  return token;
}

function whenAborted(signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    signal.addEventListener("abort", () => resolve(), { once: true });
  });
}

export async function waitForProjectTaskMutationTurn(
  token: ProjectTaskMutationToken,
): Promise<void> {
  const state = mutationStateByToken.get(token);
  if (!state) throw new Error("Task mutation token is not registered.");
  // Abort-aware wait: an unmount abort of a queued token must reject
  // promptly instead of waiting for predecessor mutations to settle
  // (started tokens are never aborted, so this only shortens the
  // never-dispatched path).
  if (!token.signal.aborted) {
    await Promise.race([state.predecessor, whenAborted(token.signal)]);
  }
  if (token.signal.aborted) {
    throw new DOMException("Task mutation was aborted before dispatch.", "AbortError");
  }
  state.started = true;
}

type ProjectTaskMutationAdmissionOptions = {
  readonly onBegin?: (token: ProjectTaskMutationToken) => void;
};

/**
 * Fenced mutation admission for React Query hooks.
 *
 * React Query runs `onMutate` BEFORE `mutationFn`. The pre-fix hook shape
 * cancelled the project-task query in `onMutate` and only acquired the
 * mutation turn later inside `mutationFn`, leaving a window in which a
 * convergence refetch could be admitted between the cancel and the mutation
 * dispatch. This admission closes that class of race for every consumer:
 * the turn is registered synchronously, awaited, and the query cancel runs
 * while the turn is HELD — so nothing can be admitted between the cancel
 * and the dispatch that follows in `mutationFn`.
 *
 * `options.onBegin` fires synchronously with the registered token so the
 * caller can track it for unmount abort before the first await.
 *
 * The pre-existing begin/wait/complete/abort exports are unchanged and
 * remain backward-compatible for the other consumers of this module
 * (use-update-task-status, use-bulk-operations).
 */
export async function admitProjectTaskMutation(
  queryClient: ProjectTaskQueryClient,
  scope: ProjectTaskScope,
  taskIds: readonly string[],
  options: ProjectTaskMutationAdmissionOptions = {},
): Promise<ProjectTaskMutationToken> {
  const token = beginProjectTaskMutation(scope, taskIds);
  options.onBegin?.(token);
  try {
    await waitForProjectTaskMutationTurn(token);
    await queryClient.cancelQueries({
      exact: true,
      queryKey: projectTaskQueryKey(scope),
    });
  } catch (error) {
    // Release the turn so queued successors and convergences are not
    // deadlocked behind a mutation that will never dispatch.
    completeProjectTaskMutation(token);
    throw error;
  }
  return token;
}

export function completeProjectTaskMutation(
  token: ProjectTaskMutationToken,
): void {
  const state = mutationStateByToken.get(token);
  if (!state || state.completed) return;
  state.completed = true;
  state.release();
  void state.tail.finally(() => {
    for (const taskKey of token.taskKeys) {
      if (mutationTailByTask.get(taskKey) === state.tail) {
        mutationTailByTask.delete(taskKey);
      }
    }
    const scopeTails = mutationTailsByScope.get(state.scopeKey);
    scopeTails?.delete(state.tail);
    if (scopeTails?.size === 0) {
      mutationTailsByScope.delete(state.scopeKey);
    }
  });
}

function beginProjectTaskConvergence(
  scope: ProjectTaskScope,
): ProjectTaskConvergenceState {
  if (!scope.organizationPublicId || !scope.projectPublicId) {
    throw new Error("Task convergence scope is incomplete.");
  }

  const scopeKey = projectTaskScopeKey(scope);
  const predecessorTails = [
    ...(mutationTailsByScope.get(scopeKey) ?? []),
  ];
  const priorConvergenceTail = convergenceTailByScope.get(scopeKey);
  if (priorConvergenceTail) predecessorTails.push(priorConvergenceTail);
  const predecessor = Promise.all(
    [...new Set(predecessorTails)].map((tail) =>
      tail.catch(() => undefined),
    ),
  ).then(() => undefined);
  let release: () => void = () => {};
  const completion = new Promise<void>((resolve) => {
    release = resolve;
  });
  const tail = predecessor.then(() => completion);
  const state = { predecessor, release, scopeKey, tail };

  convergenceTailByScope.set(scopeKey, tail);
  return state;
}

function completeProjectTaskConvergence(
  state: ProjectTaskConvergenceState,
): void {
  state.release();
  void state.tail.finally(() => {
    if (convergenceTailByScope.get(state.scopeKey) === state.tail) {
      convergenceTailByScope.delete(state.scopeKey);
    }
  });
}

export function abortProjectTaskMutation(
  token: ProjectTaskMutationToken | null,
): void {
  if (!token) return;
  const state = mutationStateByToken.get(token);
  if (state?.started) return;
  token.controller.abort();
  completeProjectTaskMutation(token);
}

/**
 * Unmount sweep over a token SET. The pre-fix hooks tracked a single token
 * ref, so rapid sequential mutations left earlier not-yet-started tokens
 * unaborted on unmount. Started tokens are left to settle —
 * abortProjectTaskMutation already no-ops on them.
 */
export function abortProjectTaskMutations(
  tokens: Iterable<ProjectTaskMutationToken | null | undefined>,
): void {
  for (const token of tokens) {
    abortProjectTaskMutation(token ?? null);
  }
}

export function isProjectTaskMutationCurrent(
  token: ProjectTaskMutationToken,
): boolean {
  if (token.signal.aborted) return false;
  return token.taskKeys.every(
    (taskKey) =>
      activeMutationByTask.get(taskKey)?.revision === token.revision,
  );
}

export async function waitForProjectTaskMutationsToSettle(
  scope: ProjectTaskScope,
  taskIds: readonly string[],
): Promise<void> {
  const taskKeys = [...new Set(taskIds)]
    .filter((taskId) => typeof taskId === "string" && taskId.length > 0)
    .map((taskId) => projectTaskMutationKey(scope, taskId));

  while (taskKeys.length > 0) {
    const tails = [
      ...new Set(
        taskKeys
          .map((taskKey) => mutationTailByTask.get(taskKey))
          .filter((tail): tail is Promise<void> => tail !== undefined),
      ),
    ];
    if (tails.length === 0) return;
    await Promise.all(tails);
    await Promise.resolve();
    const currentTails = taskKeys
      .map((taskKey) => mutationTailByTask.get(taskKey))
      .filter((tail): tail is Promise<void> => tail !== undefined);
    if (currentTails.length === 0) return;
  }
}

export async function convergeProjectTaskQuery(
  queryClient: ProjectTaskQueryClient,
  scope: ProjectTaskScope,
  _taskIds: readonly string[] = [],
): Promise<void> {
  const convergence = beginProjectTaskConvergence(scope);
  const queryKey = projectTaskQueryKey(scope);
  try {
    await convergence.predecessor;
    await queryClient.cancelQueries({ queryKey, exact: true });
    await queryClient.refetchQueries({ queryKey, exact: true, type: "all" });
  } finally {
    completeProjectTaskConvergence(convergence);
  }
}
