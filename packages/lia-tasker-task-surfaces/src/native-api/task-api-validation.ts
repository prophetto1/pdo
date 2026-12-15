import type { components, operations } from "./schema";

type Models = components["schemas"];
export type TaskCreate = Models["TaskCreate"];
export type TaskPatch = Models["TaskPatch"];
export type TaskSummary = Models["TaskSummary"];
export type TaskDetail = Models["TaskDetail"];
export type TaskBoard = Models["TaskBoard"];
export type TaskActivity = Models["TaskActivity"];
export type TaskActivityPage = Models["TaskActivityPage"];
export type TaskCommandResult =
  Models["TaskCommandNotObserved"] | Models["TaskCommandCommitted"];
export type TaskMutationOperation =
  Models["TaskCommandCommitted"]["operation_id"];
export type TaskBoardQuery = NonNullable<
  operations["lia_tasks_read_board_v1"]["parameters"]["query"]
>;
export type TaskActivityQuery = NonNullable<
  operations["lia_tasks_read_activity_v1"]["parameters"]["query"]
>;
type WriteResponses = operations["lia_tasks_create_task_v1"]["responses"];
export type TaskFailureStatus = Exclude<keyof WriteResponses, 201>;
export type TaskErrorCode = NonNullable<
  WriteResponses[TaskFailureStatus]["headers"]["X-Lia-Task-Error-Code"]
>;

type Guard<T> = (value: unknown) => value is T;
type Fields<T> = { [K in keyof T]-?: Guard<Exclude<T[K], undefined>> };

export const isRecord = (value: unknown): value is Record<string, unknown> =>
  value !== null &&
  typeof value === "object" &&
  !Array.isArray(value) &&
  [null, Object.prototype].includes(Object.getPrototypeOf(value));

export const isTaskString: Guard<string> = (value): value is string => {
  if (typeof value !== "string" || value.includes("\0")) return false;
  for (let i = 0; i < value.length; i++) {
    const n = value.charCodeAt(i);
    if (n >= 0xd800 && n <= 0xdbff) {
      const next = value.charCodeAt(++i);
      if (!(next >= 0xdc00 && next <= 0xdfff)) return false;
    } else if (n >= 0xdc00 && n <= 0xdfff) return false;
  }
  return true;
};
export const isTaskUuid: Guard<string> = (v): v is string =>
  typeof v === "string" &&
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(v);
export const isTaskCommandId: Guard<string> = (v): v is string =>
  isTaskUuid(v) && v[14] === "4" && "89ab".includes(v[19]);
export const isTaskPublicId: Guard<string> = (v): v is string =>
  isTaskString(v) && Array.from(v).length >= 1 && Array.from(v).length <= 80;
export const isTaskDate: Guard<string> = (v): v is string => {
  if (typeof v !== "string" || !/^(?!0000)[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(v))
    return false;
  const date = new Date(`${v}T00:00:00.000Z`);
  return (
    Number.isFinite(date.getTime()) &&
    date.toISOString() === `${v}T00:00:00.000Z`
  );
};
const timestamp: Guard<string> = (v): v is string => {
  if (
    typeof v !== "string" ||
    !/^(?!0000)[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$/.test(
      v,
    )
  )
    return false;
  const date = new Date(v);
  return Number.isFinite(date.getTime()) && date.toISOString() === v;
};
const integer: Guard<number> = (v): v is number => Number.isSafeInteger(v);
const nonnegative: Guard<number> = (v): v is number => integer(v) && v >= 0;
const positive: Guard<number> = (v): v is number => integer(v) && v >= 1;
const pageSize: Guard<number> = (v): v is number => positive(v) && v <= 100;
const bool: Guard<boolean> = (v): v is boolean => typeof v === "boolean";
const nonempty: Guard<string> = (v): v is string =>
  isTaskString(v) && v.length > 0;
const nullable =
  <T>(guard: Guard<T>): Guard<T | null> =>
  (v): v is T | null =>
    v === null || guard(v);
const array =
  <T>(guard: Guard<T>): Guard<T[]> =>
  (v): v is T[] =>
    Array.isArray(v) && v.every(guard);
const oneOf =
  <T extends string | number>(...values: T[]): Guard<T> =>
  (v): v is T =>
    values.some((x) => x === v);

function object<T extends object>(
  fields: Fields<T>,
  optional = false,
): Guard<T> {
  return (v): v is T => {
    if (!isRecord(v)) return false;
    if (
      Reflect.ownKeys(v).some(
        (k) => typeof k !== "string" || !Object.hasOwn(fields, k),
      )
    )
      return false;
    return Object.entries(fields).every(([key, check]) => {
      if (!Object.hasOwn(v, key)) return optional;
      // Do not let an input getter/toJSON replace the intent after validation.
      const descriptor = Object.getOwnPropertyDescriptor(v, key);
      return Boolean(
        descriptor &&
        descriptor.enumerable &&
        "value" in descriptor &&
        (check as Guard<unknown>)(descriptor.value),
      );
    });
  };
}

const jsonObject: Guard<Record<string, Models["JsonValue"]>> = (
  v,
): v is Record<string, Models["JsonValue"]> => {
  const seen = new Set<object>();
  const visit = (x: unknown): boolean => {
    if (x === null || typeof x === "boolean") return true;
    if (typeof x === "number") return Number.isFinite(x);
    if (typeof x === "string") return isTaskString(x);
    if (!(Array.isArray(x) || isRecord(x)) || seen.has(x)) return false;
    seen.add(x);
    const valid = Object.entries(x).every(
      ([key, item]) => isTaskString(key) && visit(item),
    );
    seen.delete(x);
    return valid;
  };
  try {
    return isRecord(v) && visit(v);
  } catch {
    return false;
  }
};

const label = object<Models["TaskLabel"]>({
  id: isTaskUuid,
  name: isTaskString,
  color: isTaskString,
});
const externalLink = object<Models["TaskExternalLink"]>({
  id: isTaskUuid,
  task_id: isTaskUuid,
  integration_id: nullable(isTaskString),
  resource_type: isTaskString,
  external_id: isTaskString,
  url: isTaskString,
  title: nullable(isTaskString),
  metadata: nullable(jsonObject),
});
const summaryFields = {
  id: isTaskUuid,
  project_id: isTaskPublicId,
  title: isTaskString,
  number: nullable(integer),
  position: nullable(integer),
  status: isTaskString,
  priority: nullable(isTaskString),
  description: nullable(isTaskString),
  description_included: bool,
  start_date: nullable(isTaskDate),
  due_date: nullable(isTaskDate),
  created_at: timestamp,
  assignee_id: nullable(isTaskUuid),
  assignee_name: nullable(isTaskString),
  assignee_image: nullable(isTaskString),
  parent_task_id: nullable(isTaskUuid),
  subtask_depth: nonnegative,
  labels: array(label),
  external_links: array(externalLink),
} satisfies Fields<TaskSummary>;
const summaryShape = object<TaskSummary>(summaryFields);
const detailShape = object<TaskDetail>({
  ...summaryFields,
  description_included: (v): v is true => v === true,
  descendant_count: nonnegative,
});
const validProjection = (v: TaskSummary) =>
  (v.description_included || v.description === null) &&
  v.external_links.every((link) => link.task_id === v.id);
export const isTaskSummary: Guard<TaskSummary> = (v): v is TaskSummary =>
  summaryShape(v) && validProjection(v);
export const isTaskDetail: Guard<TaskDetail> = (v): v is TaskDetail =>
  detailShape(v) && v.description_included && validProjection(v);

const pagination = object<Models["TaskPagination"]>({
  total: nonnegative,
  page: positive,
  page_size: pageSize,
  total_pages: positive,
});
const validPage = (p: Models["TaskPagination"], count: number) =>
  p.total_pages === Math.max(1, Math.ceil(p.total / p.page_size)) &&
  count ===
    Math.min(p.page_size, Math.max(0, p.total - (p.page - 1) * p.page_size));
const column = object<Models["TaskColumn"]>({
  id: isTaskString,
  slug: isTaskString,
  name: isTaskString,
  icon: nullable(isTaskString),
  is_final: bool,
  tasks: array(isTaskSummary),
});
const boardData = object<Models["TaskBoardData"]>({
  id: isTaskPublicId,
  organization_public_id: isTaskPublicId,
  name: isTaskString,
  description: nullable(isTaskString),
  task_key: isTaskString,
  columns: array(column),
  archived_tasks: array(isTaskSummary),
  planned_tasks: array(isTaskSummary),
  unmapped_tasks: array(isTaskSummary),
});
const boardShape = object<TaskBoard>({ data: boardData, pagination });
export const boardTasks = (board: TaskBoard): TaskSummary[] => [
  ...board.data.columns.flatMap((c) => c.tasks),
  ...board.data.archived_tasks,
  ...board.data.planned_tasks,
  ...board.data.unmapped_tasks,
];
export const isTaskBoard: Guard<TaskBoard> = (v): v is TaskBoard => {
  if (!boardShape(v)) return false;
  const slugs = new Set(v.data.columns.map((c) => c.slug));
  if (
    slugs.size !== v.data.columns.length ||
    v.data.columns.some(
      (c) => c.id !== c.slug || c.tasks.some((t) => t.status !== c.slug),
    )
  )
    return false;
  if (
    v.data.archived_tasks.some((t) => t.status !== "archived") ||
    v.data.planned_tasks.some((t) => t.status !== "planned")
  )
    return false;
  if (
    v.data.unmapped_tasks.some(
      (t) => slugs.has(t.status) || ["archived", "planned"].includes(t.status),
    )
  )
    return false;
  const tasks = boardTasks(v);
  return (
    tasks.every((t) => t.project_id === v.data.id) &&
    new Set(tasks.map((t) => t.id)).size === tasks.length &&
    validPage(v.pagination, tasks.length)
  );
};

export const isTaskActivity = object<TaskActivity>({
  id: isTaskUuid,
  task_id: isTaskUuid,
  type: isTaskString,
  actor_user_id: nullable(isTaskUuid),
  content: nullable(isTaskString),
  event_data: nullable(jsonObject),
  external_user_name: nullable(isTaskString),
  external_user_avatar: nullable(isTaskString),
  external_source: nullable(isTaskString),
  external_url: nullable(isTaskString),
  created_at: timestamp,
});
const activityPageShape = object<TaskActivityPage>({
  items: array(isTaskActivity),
  pagination,
});
export const isTaskActivityPage: Guard<TaskActivityPage> = (
  v,
): v is TaskActivityPage =>
  activityPageShape(v) &&
  new Set(v.items.map((a) => a.id)).size === v.items.length &&
  validPage(v.pagination, v.items.length);

const notObserved = object<Models["TaskCommandNotObserved"]>({
  command_id: isTaskCommandId,
  state: oneOf("not_observed"),
  retry_after_ms: oneOf(1000),
});
const committed = object<Models["TaskCommandCommitted"]>({
  command_id: isTaskCommandId,
  state: oneOf("committed"),
  operation_id: oneOf("lia_tasks_create_task_v1", "lia_tasks_patch_task_v1"),
  task_id: isTaskUuid,
  committed_at: timestamp,
  http_status: oneOf(200, 201),
  response: nullable(isTaskDetail),
  response_expired: bool,
});
export const isTaskCommandResult: Guard<TaskCommandResult> = (
  v,
): v is TaskCommandResult => {
  if (notObserved(v)) return true;
  return (
    committed(v) &&
    v.http_status ===
      (v.operation_id === "lia_tasks_create_task_v1" ? 201 : 200) &&
    v.response_expired === (v.response === null) &&
    (v.response === null || v.response.id === v.task_id)
  );
};

const createFields = {
  title: isTaskString,
  description: isTaskString,
  status: nonempty,
  priority: oneOf("no-priority", "low", "medium", "high", "urgent"),
  assignee_id: nullable(isTaskUuid),
  start_date: nullable(isTaskDate),
  due_date: nullable(isTaskDate),
} satisfies Fields<TaskCreate>;
const patchFields = {
  ...createFields,
  position: (v): v is number => nonnegative(v) && v <= 2147483647,
} satisfies Fields<TaskPatch>;
const createInput = object<TaskCreate>(createFields, true);
const patchInput = object<TaskPatch>(patchFields, true);

export function captureTaskInput(
  kind: "create",
  value: unknown,
): Readonly<TaskCreate>;
export function captureTaskInput(
  kind: "patch",
  value: unknown,
): Readonly<TaskPatch>;
export function captureTaskInput(
  kind: "create" | "patch",
  value: unknown,
): Readonly<TaskCreate | TaskPatch> {
  const valid =
    kind === "create"
      ? createInput(value) && Object.hasOwn(value, "title")
      : patchInput(value) && Object.keys(value).length > 0;
  if (!valid || !isRecord(value)) throw new TypeError("Invalid task input.");
  const captured: Record<string, unknown> = Object.create(null);
  for (const key of Object.keys(value)) {
    captured[key] = Object.getOwnPropertyDescriptor(value, key)!.value;
  }
  const text = JSON.stringify(captured);
  if (new TextEncoder().encode(text).byteLength > 5 * 1024 * 1024)
    throw new TypeError("Task input is too large.");
  // These generated request DTOs contain scalar fields only. JSON captures their
  // exact presence and insertion order; no defaults or date normalization.
  const snapshot: unknown = JSON.parse(text);
  if (kind === "create") {
    if (!createInput(snapshot) || !Object.hasOwn(snapshot, "title"))
      throw new TypeError("Invalid task input.");
    return Object.freeze(Object.setPrototypeOf(snapshot, null));
  }
  if (!patchInput(snapshot) || Object.keys(snapshot).length === 0)
    throw new TypeError("Invalid task input.");
  return Object.freeze(Object.setPrototypeOf(snapshot, null));
}

const activityQueryFields = {
  page: positive,
  limit: pageSize,
} satisfies Fields<TaskActivityQuery>;
const boardQueryShape = object<TaskBoardQuery>(
  {
    ...activityQueryFields,
    status: nonempty,
    priority: createFields.priority,
    assignee_id: isTaskUuid,
    due_after: isTaskDate,
    due_before: isTaskDate,
    include_description: bool,
    sort_by: oneOf(
      "created_at",
      "priority",
      "due_date",
      "position",
      "title",
      "number",
    ),
    sort_order: oneOf("asc", "desc"),
  },
  true,
);
export function captureBoardQuery(value: unknown): TaskBoardQuery {
  if (
    !boardQueryShape(value) ||
    (value.due_after && value.due_before && value.due_after > value.due_before)
  )
    throw new TypeError("Invalid task query.");
  return Object.freeze({ ...value });
}
export function captureActivityQuery(value: unknown): TaskActivityQuery {
  if (!object<TaskActivityQuery>(activityQueryFields, true)(value))
    throw new TypeError("Invalid activity query.");
  return Object.freeze({ ...value });
}

export const isSupportReference: Guard<string> = (v): v is string =>
  typeof v === "string" && /^[0-9a-f]{32}$/.test(v);

export const taskErrorPolicy = {
  invalid_json: { status: 400, message: "The task request could not be read." },
  credential_revoked: { status: 401, message: "Sign in to continue." },
  write_forbidden: {
    status: 403,
    message: "You do not have permission to change these tasks.",
  },
  credential_kind_unsupported: {
    status: 403,
    message: "This credential cannot access tasks.",
  },
  resource_not_found: {
    status: 404,
    message: "The task or project is unavailable.",
  },
  invalid_status: { status: 409, message: "Choose a current project status." },
  invalid_assignee: {
    status: 409,
    message: "Choose a current project member.",
  },
  idempotency_conflict: {
    status: 409,
    message:
      "This save identifier belongs to another request. Check the previous save.",
  },
  command_result_expired: {
    status: 409,
    message: "This save completed. Reload the task to see its current state.",
  },
  request_too_large: { status: 413, message: "The task request is too large." },
  unsupported_media_type: {
    status: 415,
    message: "The task request format is unsupported.",
  },
  invalid_request: {
    status: 422,
    message: "Check the task fields and try again.",
  },
  idempotency_key_required: {
    status: 422,
    message: "The save identifier is invalid.",
  },
  task_internal_error: {
    status: 500,
    message: "The task service could not confirm the result.",
  },
  domain_contract_invalid: {
    status: 502,
    message: "The task service returned an unverified result.",
  },
  task_domain_unavailable: {
    status: 503,
    message: "The task service is unavailable.",
  },
  command_busy: {
    status: 503,
    message: "The save could not finish. Retry this same save.",
  },
  command_outcome_unknown: { status: 504, message: "Save outcome unknown." },
  task_domain_timeout: { status: 504, message: "The task request timed out." },
} satisfies Record<
  TaskErrorCode,
  { status: TaskFailureStatus; message: string }
>;
