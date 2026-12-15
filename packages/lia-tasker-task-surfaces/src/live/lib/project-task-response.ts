import type { ProjectWithTasks } from "../../../donor/apps/web/src/types/project";
import type Task from "../../../donor/apps/web/src/types/task";
import type { ProjectTaskScope } from "./project-task-query";

export type DecodedProjectTask = {
  id: string;
  title: string;
  number: number | null;
  description: string | null;
  status: string;
  priority: string | null;
  startDate: string | null;
  dueDate: string | null;
  position: number | null;
  createdAt: string;
  updatedAt?: string;
  userId: string | null;
  assigneeName: string | null;
  assigneeId: string | null;
  assigneeImage: string | null;
  projectId: string;
  columnId?: string | null;
  parentTaskId?: string | null;
  subtaskDepth?: number;
  descendantCount?: number;
  labels: Array<{
    id: string;
    name: string;
    color: string;
  }>;
  externalLinks: Array<{
    id: string;
    taskId: string;
    integrationId: string | null;
    resourceType: string;
    externalId: string;
    url: string;
    title: string | null;
    metadata: Record<string, unknown> | null;
  }>;
};

export type DecodedProjectTaskBoard = ProjectWithTasks & {
  columns: Array<
    ProjectWithTasks["columns"][number] & {
      id: string;
      slug: string;
      tasks: Task[];
    }
  >;
};

export type DecodedBulkOperationResult = {
  success: true;
  updatedCount: number;
};

type UnknownRecord = Record<string, unknown>;

type TaskExpectation = {
  projectPublicId: string;
  taskId?: string;
  statuses?: ReadonlySet<string>;
};

const isRecord = (value: unknown): value is UnknownRecord =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isNullableString = (value: unknown) =>
  typeof value === "string" || value === null;

const isNullableFiniteNumber = (value: unknown) =>
  value === null || (typeof value === "number" && Number.isFinite(value));

const isNonNegativeInteger = (value: unknown): value is number =>
  typeof value === "number" && Number.isInteger(value) && value >= 0;

const hasOptionalString = (record: UnknownRecord, key: string) =>
  !(key in record) || typeof record[key] === "string";

const hasOptionalNullableString = (record: UnknownRecord, key: string) =>
  !(key in record) || isNullableString(record[key]);

const hasOptionalNonNegativeInteger = (record: UnknownRecord, key: string) =>
  !(key in record) || isNonNegativeInteger(record[key]);

function decodeTask(
  value: unknown,
  expectation: TaskExpectation,
  fail: () => never,
): DecodedProjectTask {
  if (!isRecord(value)) fail();
  if (
    typeof value.id !== "string" ||
    typeof value.title !== "string" ||
    !isNullableFiniteNumber(value.number) ||
    !isNullableString(value.description) ||
    typeof value.status !== "string" ||
    !isNullableString(value.priority) ||
    !isNullableString(value.startDate) ||
    !isNullableString(value.dueDate) ||
    !isNullableFiniteNumber(value.position) ||
    typeof value.createdAt !== "string" ||
    !isNullableString(value.userId) ||
    !isNullableString(value.assigneeName) ||
    !isNullableString(value.assigneeId) ||
    !isNullableString(value.assigneeImage) ||
    typeof value.projectId !== "string" ||
    !Array.isArray(value.labels) ||
    !Array.isArray(value.externalLinks)
  ) {
    fail();
  }
  if (
    (expectation.taskId !== undefined && value.id !== expectation.taskId) ||
    value.projectId !== expectation.projectPublicId ||
    (expectation.statuses && !expectation.statuses.has(value.status)) ||
    !hasOptionalString(value, "updatedAt") ||
    !hasOptionalNullableString(value, "columnId") ||
    !hasOptionalNullableString(value, "parentTaskId") ||
    !hasOptionalNonNegativeInteger(value, "subtaskDepth") ||
    !hasOptionalNonNegativeInteger(value, "descendantCount")
  ) {
    fail();
  }

  for (const label of value.labels) {
    if (
      !isRecord(label) ||
      typeof label.id !== "string" ||
      typeof label.name !== "string" ||
      typeof label.color !== "string"
    ) {
      fail();
    }
  }

  for (const link of value.externalLinks) {
    if (
      !isRecord(link) ||
      typeof link.id !== "string" ||
      typeof link.taskId !== "string" ||
      !isNullableString(link.integrationId) ||
      typeof link.resourceType !== "string" ||
      typeof link.externalId !== "string" ||
      typeof link.url !== "string" ||
      !isNullableString(link.title) ||
      (link.metadata !== null && !isRecord(link.metadata))
    ) {
      fail();
    }
  }

  return value as unknown as DecodedProjectTask;
}

export function decodeProjectTaskResponse(
  value: unknown,
  {
    scope,
    status,
    taskId,
  }: {
    scope: ProjectTaskScope;
    status?: string;
    taskId: string;
  },
): DecodedProjectTask {
  const fail = (): never => {
    throw new Error("Invalid Tasker task response.");
  };
  return decodeTask(
    value,
    {
      projectPublicId: scope.projectPublicId,
      taskId,
      ...(status === undefined ? {} : { statuses: new Set([status]) }),
    },
    fail,
  );
}

export function decodeBulkOperationResponse(
  value: unknown,
  maximumUpdatedCount: number,
): DecodedBulkOperationResult {
  if (!isRecord(value)) {
    throw new Error("Invalid Tasker bulk operation response.");
  }
  const updatedCount = value.updatedCount;
  if (
    value.success !== true ||
    !isNonNegativeInteger(updatedCount) ||
    updatedCount > maximumUpdatedCount
  ) {
    throw new Error("Invalid Tasker bulk operation response.");
  }
  return value as DecodedBulkOperationResult;
}

export function decodeProjectTaskBoardResponse(
  value: unknown,
  scope: ProjectTaskScope,
): DecodedProjectTaskBoard {
  const fail = (): never => {
    throw new Error("Invalid Tasker task board response.");
  };
  if (!isRecord(value)) {
    throw new Error("Invalid Tasker task board response.");
  }
  const project = value.data;
  const pagination = value.pagination;
  if (!isRecord(project) || !isRecord(pagination)) {
    throw new Error("Invalid Tasker task board response.");
  }
  const columns = project.columns;
  const archivedTasks = project.archivedTasks;
  const plannedTasks = project.plannedTasks;
  if (
    project.id !== scope.projectPublicId ||
    project.workspaceId !== scope.organizationPublicId ||
    typeof project.name !== "string" ||
    typeof project.slug !== "string" ||
    !isNullableString(project.icon) ||
    !isNullableString(project.description) ||
    typeof project.isPublic !== "boolean" ||
    !Array.isArray(columns) ||
    !Array.isArray(archivedTasks) ||
    !Array.isArray(plannedTasks) ||
    !isNonNegativeInteger(pagination.total) ||
    !isNonNegativeInteger(pagination.page) ||
    pagination.page < 1 ||
    !isNonNegativeInteger(pagination.pageSize) ||
    !isNonNegativeInteger(pagination.totalPages) ||
    pagination.totalPages < 1
  ) {
    throw new Error("Invalid Tasker task board response.");
  }

  const taskIds = new Set<string>();
  const columnIds = new Set<string>();
  const decodeCollection = (
    tasks: unknown[],
    statuses: ReadonlySet<string>,
  ): DecodedProjectTask[] =>
    tasks.map((taskValue) => {
      const task = decodeTask(
        taskValue,
        { projectPublicId: scope.projectPublicId, statuses },
        fail,
      );
      if (taskIds.has(task.id)) fail();
      taskIds.add(task.id);
      return task;
    });

  for (const columnValue of columns) {
    if (
      !isRecord(columnValue) ||
      typeof columnValue.id !== "string" ||
      typeof columnValue.slug !== "string" ||
      typeof columnValue.name !== "string" ||
      !isNullableString(columnValue.icon) ||
      typeof columnValue.isFinal !== "boolean" ||
      !Array.isArray(columnValue.tasks) ||
      columnIds.has(columnValue.id) ||
      columnIds.has(columnValue.slug)
    ) {
      fail();
    }
    columnIds.add(columnValue.id);
    columnIds.add(columnValue.slug);
    decodeCollection(
      columnValue.tasks,
      new Set([columnValue.id, columnValue.slug]),
    );
  }

  decodeCollection(plannedTasks, new Set(["planned"]));
  decodeCollection(archivedTasks, new Set(["archived"]));

  return project as unknown as DecodedProjectTaskBoard;
}
