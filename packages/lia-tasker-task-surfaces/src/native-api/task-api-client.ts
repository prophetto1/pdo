import { createLiaOpenApiClient } from "./client";
import {
  captureActivityQuery,
  captureBoardQuery,
  captureTaskInput,
  isRecord,
  isSupportReference,
  isTaskActivityPage,
  isTaskBoard,
  isTaskCommandId,
  isTaskCommandResult,
  isTaskDetail,
  isTaskPublicId,
  isTaskString,
  isTaskUuid,
  taskErrorPolicy,
  type TaskActivityPage,
  type TaskActivityQuery,
  type TaskBoard,
  type TaskBoardQuery,
  type TaskCommandResult,
  type TaskCreate,
  type TaskDetail,
  type TaskErrorCode,
  type TaskPatch,
} from "./task-api-validation";

export type TaskClientScope = Readonly<{
  accountUserId: string;
  organizationPublicId: string;
  projectPublicId: string;
}>;
export type TaskAttemptOutcome =
  "none" | "not_sent" | "not_committed" | "unknown" | "committed";
export type TaskClientErrorCode =
  | TaskErrorCode
  | "invalid_response"
  | "invalid_input"
  | "transport_error"
  | "scope_changed"
  | "collection_changed";

/** Outcome describes this attempt; a recovery controller must retain any earlier uncertainty. */
export class TaskApiError extends Error {
  readonly name = "TaskApiError";
  constructor(
    readonly code: TaskClientErrorCode,
    readonly attemptOutcome: TaskAttemptOutcome,
    readonly status: number | null = null,
    readonly referenceId: string | null = null,
    readonly committedTaskId: string | null = null,
  ) {
    super(
      attemptOutcome === "unknown"
        ? "Save outcome unknown."
        : Object.hasOwn(taskErrorPolicy, code)
          ? taskErrorPolicy[code as TaskErrorCode].message
          : {
              invalid_response:
                "The task service returned an unverified result.",
              invalid_input: "Check the task request and try again.",
              transport_error: "The task service could not be reached.",
              scope_changed:
                "The task request belongs to a previous account or project.",
              collection_changed: "Tasks changed while loading. Try again.",
            }[code as "invalid_response"],
    );
  }
}

export type TaskWriteResult = Readonly<{
  task: TaskDetail;
  commandId: string;
  replayed: boolean;
  /** A historical command result must be followed by a current read. */
  requiresRefetch: boolean;
}>;
type RequestOptions = { signal?: AbortSignal };
type WriteOptions = RequestOptions & { commandId: string };
export type TaskApiClient = Readonly<{
  scope: TaskClientScope;
  isCurrent: () => boolean;
  dispose: () => void;
  readBoard: (
    query?: TaskBoardQuery,
    options?: RequestOptions,
  ) => Promise<TaskBoard>;
  readTask: (taskId: string, options?: RequestOptions) => Promise<TaskDetail>;
  createTask: (
    payload: TaskCreate,
    options: WriteOptions,
  ) => Promise<TaskWriteResult>;
  patchTask: (
    taskId: string,
    payload: TaskPatch,
    options: WriteOptions,
  ) => Promise<TaskWriteResult>;
  readActivity: (
    taskId: string,
    query?: TaskActivityQuery,
    options?: RequestOptions,
  ) => Promise<TaskActivityPage>;
  readCommand: (
    commandId: string,
    options?: RequestOptions,
  ) => Promise<TaskCommandResult>;
}>;

export function taskLocation(scope: TaskClientScope, taskId: string): string {
  // Match the API's urllib.parse.quote(segment, safe="") canonical Location.
  const segment = (value: string) =>
    encodeURIComponent(value).replace(
      /[!'()*]/g,
      (character) => `%${character.charCodeAt(0).toString(16).toUpperCase()}`,
    );
  return `/api/o/${segment(scope.organizationPublicId)}/projects/${segment(scope.projectPublicId)}/tasks/${taskId}`;
}

export function createTaskApiClient({
  baseUrl,
  scope: suppliedScope,
  isCurrent: scopeIsCurrent,
  onUnauthorized,
  fetch: fetcher = globalThis.fetch,
}: {
  baseUrl: string;
  scope: TaskClientScope;
  isCurrent: () => boolean;
  onUnauthorized: () => void;
  fetch?: typeof fetch;
}): TaskApiClient {
  const scope = Object.freeze({ ...suppliedScope });
  if (
    !isTaskUuid(scope.accountUserId) ||
    !isTaskPublicId(scope.organizationPublicId) ||
    !isTaskPublicId(scope.projectPublicId) ||
    [scope.organizationPublicId, scope.projectPublicId].some(
      (v) => v === "." || v === "..",
    )
  ) {
    throw new TaskApiError("invalid_input", "not_sent");
  }
  let base: URL;
  try {
    base = new URL(
      baseUrl,
      typeof window === "undefined" ? undefined : window.location.origin,
    );
  } catch {
    throw new TaskApiError("invalid_input", "not_sent");
  }
  if (
    !["http:", "https:"].includes(base.protocol) ||
    base.username ||
    base.password ||
    base.search ||
    base.hash ||
    (base.protocol === "http:" &&
      !["127.0.0.1", "localhost", "[::1]"].includes(base.hostname))
  ) {
    throw new TaskApiError("invalid_input", "not_sent");
  }
  const lifetime = new AbortController();
  const isCurrent = () => {
    try {
      return !lifetime.signal.aborted && scopeIsCurrent();
    } catch {
      return false;
    }
  };
  const client = createLiaOpenApiClient({
    baseUrl: base.href.replace(/\/$/, ""),
    credentials: "include",
    fetch: async (input, init) => {
      const request = new Request(input, init);
      if (!isCurrent() || request.signal.aborted)
        throw new TaskApiError("scope_changed", "not_sent");
      const response = await fetcher(request);
      if (response.status === 401 && isCurrent()) {
        // Clearing auth must not itself change the server's result or leak an exception.
        try {
          onUnauthorized();
        } catch {
          /* The host owns auth notification. */
        }
      }
      return response;
    },
  });
  const path = {
    organization_public_id: scope.organizationPublicId,
    project_id: scope.projectPublicId,
  };
  const options = (signal?: AbortSignal) => ({
    cache: "no-store" as const,
    credentials: "include" as const,
    redirect: "error" as const,
    signal: signal
      ? AbortSignal.any([lifetime.signal, signal])
      : lifetime.signal,
  });
  const requireCurrent = (write = false, dispatched = false) => {
    if (!isCurrent())
      throw new TaskApiError(
        "scope_changed",
        write ? (dispatched ? "unknown" : "not_sent") : "none",
      );
  };
  const input = <T>(capture: () => T): T => {
    requireCurrent(true);
    try {
      return capture();
    } catch {
      throw new TaskApiError("invalid_input", "not_sent");
    }
  };
  const uuid = (value: string, command = false) => {
    if (!(command ? isTaskCommandId(value) : isTaskUuid(value)))
      throw new TaskApiError("invalid_input", "not_sent");
    return value;
  };
  const locationTask = (location: string | null): string | null => {
    if (!location) return null;
    const taskId = location.slice(location.lastIndexOf("/") + 1);
    return isTaskUuid(taskId) && location === taskLocation(scope, taskId)
      ? taskId
      : null;
  };
  const responseError = (
    response: Response,
    value: unknown,
    commandId?: string,
    targetId?: string,
  ): TaskApiError => {
    const unknown = () =>
      new TaskApiError(
        "invalid_response",
        commandId ? "unknown" : "none",
        response.status,
      );
    if (
      !isRecord(value) ||
      !isTaskString(value.detail) ||
      !isSupportReference(value.reference_id) ||
      response.headers.get("X-Lia-Reference-Id") !== value.reference_id
    )
      return unknown();
    const echo = response.headers.get("X-Lia-Command-Id");
    if (commandId && echo !== null && echo !== commandId) return unknown();
    const rawCode = response.headers.get("X-Lia-Task-Error-Code");
    let code: TaskErrorCode | undefined;
    if (rawCode !== null) {
      if (!Object.hasOwn(taskErrorPolicy, rawCode)) return unknown();
      code = rawCode as TaskErrorCode;
      if (taskErrorPolicy[code].status !== response.status) return unknown();
    }
    if (code === "command_result_expired") {
      const taskId = locationTask(response.headers.get("Location"));
      if (
        !commandId ||
        echo !== commandId ||
        !taskId ||
        (targetId && taskId !== targetId)
      )
        return unknown();
      return new TaskApiError(
        code,
        "committed",
        response.status,
        value.reference_id,
        taskId,
      );
    }
    const knownRejection =
      (code !== undefined && response.status < 500) ||
      (code === undefined && [401, 403, 404].includes(response.status)) ||
      code === "task_domain_unavailable" ||
      code === "command_busy";
    return new TaskApiError(
      code ??
        (
          {
            401: "credential_revoked",
            403: "write_forbidden",
            404: "resource_not_found",
          } as const
        )[response.status as 401] ??
        "transport_error",
      commandId ? (knownRejection ? "not_committed" : "unknown") : "none",
      response.status,
      value.reference_id,
    );
  };
  async function execute<T>(
    send: () => Promise<{
      response: Response;
      data?: unknown;
      error?: unknown;
    }>,
    validate: (value: unknown) => value is T,
    expectedStatus: number,
    commandId?: string,
    targetId?: string,
  ): Promise<{ data: T; response: Response }> {
    requireCurrent(Boolean(commandId));
    try {
      const result = await send();
      // A stale response must never clear a new account or populate its cache.
      // 401's auth callback can already have disposed this account's client.
      if (result.response.status !== 401)
        requireCurrent(Boolean(commandId), true);
      const response = result.response;
      const cache = (response.headers.get("Cache-Control") ?? "")
        .toLowerCase()
        .split(",")
        .map((v) => v.trim());
      if (
        response.redirected ||
        !cache.includes("private") ||
        !cache.includes("no-store") ||
        cache.includes("public") ||
        !/^application\/json(?:\s*;\s*charset=utf-8)?$/i.test(
          response.headers.get("Content-Type") ?? "",
        )
      ) {
        throw new TaskApiError(
          "invalid_response",
          commandId ? "unknown" : "none",
          response.status,
        );
      }
      if (!response.ok)
        throw responseError(response, result.error, commandId, targetId);
      requireCurrent(Boolean(commandId), true);
      if (response.status !== expectedStatus || !validate(result.data))
        throw new TaskApiError(
          "invalid_response",
          commandId ? "unknown" : "none",
          response.status,
        );
      if (
        commandId &&
        (response.headers.get("X-Lia-Command-Id") !== commandId ||
          !["true", "false"].includes(
            response.headers.get("Idempotency-Replayed") ?? "",
          ))
      ) {
        throw new TaskApiError("invalid_response", "unknown", response.status);
      }
      return { data: result.data, response };
    } catch (error) {
      if (error instanceof TaskApiError) throw error;
      // Fetch/JSON errors contain URLs or remote text. Never expose or wrap them.
      throw new TaskApiError("transport_error", commandId ? "unknown" : "none");
    }
  }
  async function write(
    send: () => Promise<{
      response: Response;
      data?: unknown;
      error?: unknown;
    }>,
    status: 200 | 201,
    commandId: string,
    targetId?: string,
  ): Promise<TaskWriteResult> {
    const { data, response } = await execute(
      send,
      (v): v is TaskDetail =>
        isTaskDetail(v) &&
        v.project_id === scope.projectPublicId &&
        (!targetId || v.id === targetId),
      status,
      commandId,
      targetId,
    );
    const location = response.headers.get("Location");
    if (
      (status === 201 || location !== null) &&
      locationTask(location) !== data.id
    )
      throw new TaskApiError("invalid_response", "unknown", status);
    const replayed = response.headers.get("Idempotency-Replayed") === "true";
    return Object.freeze({
      task: data,
      commandId,
      replayed,
      requiresRefetch: replayed,
    });
  }
  return Object.freeze({
    scope,
    isCurrent,
    dispose: () => lifetime.abort(),
    async readBoard(query: TaskBoardQuery = {}, request: RequestOptions = {}) {
      const q = input(() => captureBoardQuery(query));
      const { data } = await execute(
        () =>
          client.GET(
            "/api/o/{organization_public_id}/projects/{project_id}/tasks/board",
            {
              params: { path, query: q },
              ...options(request.signal),
            },
          ),
        (v): v is TaskBoard =>
          isTaskBoard(v) &&
          v.data.id === scope.projectPublicId &&
          v.data.organization_public_id === scope.organizationPublicId &&
          v.pagination.page === (q.page ?? 1) &&
          v.pagination.page_size === (q.limit ?? 50) &&
          [
            ...v.data.columns.flatMap((c) => c.tasks),
            ...v.data.archived_tasks,
            ...v.data.planned_tasks,
            ...v.data.unmapped_tasks,
          ].every(
            (t) => t.description_included === (q.include_description ?? false),
          ),
        200,
      );
      return data;
    },
    async readTask(taskId: string, request: RequestOptions = {}) {
      const id = uuid(taskId);
      const { data } = await execute(
        () =>
          client.GET(
            "/api/o/{organization_public_id}/projects/{project_id}/tasks/{task_id}",
            {
              params: { path: { ...path, task_id: id } },
              ...options(request.signal),
            },
          ),
        (v): v is TaskDetail =>
          isTaskDetail(v) &&
          v.id === id &&
          v.project_id === scope.projectPublicId,
        200,
      );
      return data;
    },
    async createTask(payload: TaskCreate, request: WriteOptions) {
      const body = input(() => captureTaskInput("create", payload));
      const commandId = uuid(request.commandId, true);
      return write(
        () =>
          client.POST(
            "/api/o/{organization_public_id}/projects/{project_id}/tasks",
            {
              params: { path, header: { "Idempotency-Key": commandId } },
              body,
              ...options(request.signal),
            },
          ),
        201,
        commandId,
      );
    },
    async patchTask(taskId: string, payload: TaskPatch, request: WriteOptions) {
      const body = input(() => captureTaskInput("patch", payload));
      const id = uuid(taskId),
        commandId = uuid(request.commandId, true);
      return write(
        () =>
          client.PATCH(
            "/api/o/{organization_public_id}/projects/{project_id}/tasks/{task_id}",
            {
              params: {
                path: { ...path, task_id: id },
                header: { "Idempotency-Key": commandId },
              },
              body,
              ...options(request.signal),
            },
          ),
        200,
        commandId,
        id,
      );
    },
    async readActivity(
      taskId: string,
      query: TaskActivityQuery = {},
      request: RequestOptions = {},
    ) {
      const id = uuid(taskId),
        q = input(() => captureActivityQuery(query));
      const { data } = await execute(
        () =>
          client.GET(
            "/api/o/{organization_public_id}/projects/{project_id}/tasks/{task_id}/activity",
            {
              params: { path: { ...path, task_id: id }, query: q },
              ...options(request.signal),
            },
          ),
        (v): v is TaskActivityPage =>
          isTaskActivityPage(v) &&
          v.items.every((a) => a.task_id === id) &&
          v.pagination.page === (q.page ?? 1) &&
          v.pagination.page_size === (q.limit ?? 50),
        200,
      );
      return data;
    },
    async readCommand(commandId: string, request: RequestOptions = {}) {
      const id = uuid(commandId, true);
      const { data } = await execute(
        () =>
          client.GET(
            "/api/o/{organization_public_id}/projects/{project_id}/tasks/commands/{command_id}",
            {
              params: { path: { ...path, command_id: id } },
              ...options(request.signal),
            },
          ),
        (v): v is TaskCommandResult =>
          isTaskCommandResult(v) &&
          v.command_id === id &&
          (v.state === "not_observed" ||
            v.response === null ||
            v.response.project_id === scope.projectPublicId),
        200,
      );
      return data;
    },
  });
}
