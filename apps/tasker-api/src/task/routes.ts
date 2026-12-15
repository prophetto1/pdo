import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";
import { isTaskPriority } from "./priority.js";
import type { MoveTaskInput } from "./move.js";

export type TaskLabelView = {
  id: string;
  name: string;
  color: string;
};

export type TaskExternalLinkView = {
  id: string;
  taskId: string;
  integrationId: string | null;
  resourceType: string;
  externalId: string;
  url: string;
  title: string | null;
  metadata: Record<string, unknown> | null;
};

export type TaskView = {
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
  userId: string | null;
  assigneeName: string | null;
  assigneeId: string | null;
  assigneeImage: string | null;
  projectId: string;
  parentTaskId?: string | null;
  subtaskDepth?: number;
  descendantCount?: number;
  labels: TaskLabelView[];
  externalLinks: TaskExternalLinkView[];
};

export type TaskListOptions = {
  assigneeId?: string;
  dueAfter?: string;
  dueBefore?: string;
  includeDescription?: boolean;
  limit?: number;
  page?: number;
  priority?: string;
  sortBy?: "createdAt" | "priority" | "dueDate" | "position" | "title" | "number";
  sortOrder?: "asc" | "desc";
  status?: string;
};

export type CreateTaskInput = {
  title: string;
  description: string;
  userId?: string;
  status: string;
  startDate?: string;
  dueDate?: string;
  priority: string;
};

export type UpdateTaskInput = CreateTaskInput & {
  projectId: string;
  position: number;
};

export type BulkTaskOperation =
  | "updateStatus"
  | "updatePriority"
  | "updateAssignee"
  | "delete"
  | "addLabel"
  | "removeLabel"
  | "updateDueDate";

export type BulkTaskInput = {
  taskIds: string[];
  operation: BulkTaskOperation;
  value?: string | null;
};

export type TaskBoardResponse = {
  data: {
    id: string;
    name: string;
    slug: string;
    icon: string | null;
    description: string | null;
    isPublic: boolean;
    workspaceId: string;
    columns: Array<{
      id: string;
      slug: string;
      name: string;
      icon: string | null;
      isFinal: boolean;
      tasks: TaskView[];
    }>;
    archivedTasks: TaskView[];
    plannedTasks: TaskView[];
  };
  pagination: {
    total: number;
    page: number;
    pageSize: number;
    totalPages: number;
  };
};

export type MoveTaskResponse = {
  task: TaskView;
  movedTaskIds: string[];
  sourceProjectId: string;
  destinationProjectId: string;
};

export interface TaskService {
  listProjectTasks(
    context: TaskerAuthorizationContext,
    options: TaskListOptions,
  ): Promise<TaskBoardResponse>;
  createTask(
    context: TaskerAuthorizationContext,
    input: CreateTaskInput,
  ): Promise<TaskView>;
  getTask(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<TaskView>;
  updateTask(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: UpdateTaskInput,
  ): Promise<TaskView>;
  updateTaskStatus(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { status: string },
  ): Promise<TaskView>;
  updateTaskPriority(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { priority: string },
  ): Promise<TaskView>;
  updateTaskAssignee(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { userId: string | null },
  ): Promise<TaskView>;
  updateTaskDueDate(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { dueDate?: string | null },
  ): Promise<TaskView>;
  updateTaskTitle(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { title: string },
  ): Promise<TaskView>;
  updateTaskDescription(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { description: string },
  ): Promise<TaskView>;
  deleteTask(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<TaskView>;
  bulkUpdateTasks(
    context: TaskerAuthorizationContext,
    input: BulkTaskInput,
  ): Promise<{ success: true; updatedCount: number }>;
  moveTask(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: MoveTaskInput,
  ): Promise<MoveTaskResponse>;
}

const scopedProject = (
  context: TaskerAuthorizationContext,
  requestedProjectPublicId: string,
) => context.projectPublicId === requestedProjectPublicId;

const canWrite = (context: TaskerAuthorizationContext) =>
  context.membershipRole === "owner" || context.membershipRole === "editor";

const writeForbidden = () => ({
  error: "Tasker write access requires a Lia project owner or editor.",
});

const listOptions = (url: string): TaskListOptions => {
  const search = new URL(url).searchParams;
  const options: TaskListOptions = {};
  const copy = (key: keyof TaskListOptions) => {
    const value = search.get(key);
    if (value) Object.assign(options, { [key]: value });
  };
  copy("status");
  copy("priority");
  copy("assigneeId");
  copy("dueBefore");
  copy("dueAfter");

  if (search.get("includeDescription") === "false") {
    options.includeDescription = false;
  }

  const page = Number(search.get("page"));
  if (Number.isInteger(page) && page > 0) options.page = page;
  const limit = Number(search.get("limit"));
  if (Number.isInteger(limit) && limit > 0) options.limit = limit;

  const sortBy = search.get("sortBy");
  if (
    sortBy === "createdAt" ||
    sortBy === "priority" ||
    sortBy === "dueDate" ||
    sortBy === "position" ||
    sortBy === "title" ||
    sortBy === "number"
  ) {
    options.sortBy = sortBy;
  }
  const sortOrder = search.get("sortOrder");
  if (sortOrder === "asc" || sortOrder === "desc") {
    options.sortOrder = sortOrder;
  }
  return options;
};

const readCreateTaskInput = async (request: Request): Promise<CreateTaskInput> => {
  const payload: unknown = await request.json();
  if (typeof payload !== "object" || payload === null) {
    throw new Error("Invalid task payload");
  }
  const input = payload as Record<string, unknown>;
  if (
    typeof input.title !== "string" ||
    typeof input.description !== "string" ||
    typeof input.status !== "string" ||
    typeof input.priority !== "string"
  ) {
    throw new Error("Invalid task payload");
  }
  return {
    title: input.title,
    description: input.description,
    status: input.status,
    priority: input.priority,
    ...(typeof input.userId === "string" ? { userId: input.userId } : {}),
    ...(typeof input.startDate === "string"
      ? { startDate: input.startDate }
      : {}),
    ...(typeof input.dueDate === "string" ? { dueDate: input.dueDate } : {}),
  };
};

const readRecord = async (request: Request): Promise<Record<string, unknown>> => {
  const payload: unknown = await request.json();
  if (typeof payload !== "object" || payload === null) {
    throw new Error("Invalid task payload");
  }
  return payload as Record<string, unknown>;
};

const stringField = (payload: Record<string, unknown>, key: string): string => {
  const value = payload[key];
  if (typeof value !== "string") throw new Error(`Invalid ${key}`);
  return value;
};

const readUpdateTaskInput = async (request: Request): Promise<UpdateTaskInput> => {
  const input = await readRecord(request);
  if (typeof input.position !== "number") throw new Error("Invalid position");
  return {
    title: stringField(input, "title"),
    description: stringField(input, "description"),
    status: stringField(input, "status"),
    priority: stringField(input, "priority"),
    projectId: stringField(input, "projectId"),
    position: input.position,
    ...(typeof input.userId === "string" ? { userId: input.userId } : {}),
    ...(typeof input.startDate === "string"
      ? { startDate: input.startDate }
      : {}),
    ...(typeof input.dueDate === "string" ? { dueDate: input.dueDate } : {}),
  };
};

export const createTaskRoutes = (service: TaskService) => {
  const routes = new Hono<TaskerHonoEnvironment>();

  routes.get("/tasks/:projectId", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!scopedProject(authorization, context.req.param("projectId"))) {
      return context.json(
        { error: "Tasker session does not match the requested Lia project." },
        403,
      );
    }
    return context.json(
      await service.listProjectTasks(authorization, listOptions(context.req.url)),
    );
  });

  routes.post("/:projectId", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!scopedProject(authorization, context.req.param("projectId"))) {
      return context.json(
        { error: "Tasker session does not match the requested Lia project." },
        403,
      );
    }
    if (!canWrite(authorization)) {
      return context.json(writeForbidden(), 403);
    }
    const input = await readCreateTaskInput(context.req.raw);
    if (!isTaskPriority(input.priority)) {
      return context.json(
        { error: `Invalid task priority: ${input.priority}` },
        400,
      );
    }
    return context.json(await service.createTask(authorization, input));
  });

  routes.get("/:id", async (context) =>
    context.json(
      await service.getTask(
        context.get("taskerAuthorization"),
        context.req.param("id"),
      ),
    ),
  );

  routes.patch("/bulk", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    const taskIds = payload.taskIds;
    const operation = payload.operation;
    if (!Array.isArray(taskIds) || !taskIds.every((id) => typeof id === "string")) {
      return context.json({ error: "taskIds must be a string array." }, 400);
    }
    if (
      operation !== "updateStatus" &&
      operation !== "updatePriority" &&
      operation !== "updateAssignee" &&
      operation !== "delete" &&
      operation !== "addLabel" &&
      operation !== "removeLabel" &&
      operation !== "updateDueDate"
    ) {
      return context.json({ error: "Invalid bulk task operation." }, 400);
    }
    return context.json(
      await service.bulkUpdateTasks(authorization, {
        taskIds,
        operation,
        ...(typeof payload.value === "string" || payload.value === null
          ? { value: payload.value }
          : {}),
      }),
    );
  });

  routes.put("/status/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.updateTaskStatus(authorization, context.req.param("id"), {
        status: stringField(payload, "status"),
      }),
    );
  });

  routes.put("/priority/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.updateTaskPriority(authorization, context.req.param("id"), {
        priority: stringField(payload, "priority"),
      }),
    );
  });

  routes.put("/assignee/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    if (typeof payload.userId !== "string" && payload.userId !== null) {
      return context.json({ error: "Invalid userId" }, 400);
    }
    return context.json(
      await service.updateTaskAssignee(authorization, context.req.param("id"), {
        userId: payload.userId,
      }),
    );
  });

  routes.put("/due-date/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    const dueDate = payload.dueDate;
    if (typeof dueDate !== "string" && dueDate !== null && dueDate !== undefined) {
      return context.json({ error: "Invalid dueDate" }, 400);
    }
    return context.json(
      await service.updateTaskDueDate(authorization, context.req.param("id"), {
        dueDate,
      }),
    );
  });

  routes.put("/title/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.updateTaskTitle(authorization, context.req.param("id"), {
        title: stringField(payload, "title"),
      }),
    );
  });

  routes.put("/description/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.updateTaskDescription(
        authorization,
        context.req.param("id"),
        { description: stringField(payload, "description") },
      ),
    );
  });

  routes.put("/move/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    if (typeof payload.destinationProjectId !== "string") {
      return context.json({ error: "Invalid destinationProjectId" }, 400);
    }
    if (
      payload.destinationStatus !== undefined &&
      typeof payload.destinationStatus !== "string"
    ) {
      return context.json({ error: "Invalid destinationStatus" }, 400);
    }
    return context.json(
      await service.moveTask(authorization, context.req.param("id"), {
        destinationProjectId: payload.destinationProjectId,
        ...(typeof payload.destinationStatus === "string"
          ? { destinationStatus: payload.destinationStatus }
          : {}),
      }),
    );
  });

  routes.put("/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const input = await readUpdateTaskInput(context.req.raw);
    if (!scopedProject(authorization, input.projectId)) {
      return context.json(
        { error: "Tasker session does not match the requested Lia project." },
        403,
      );
    }
    return context.json(
      await service.updateTask(authorization, context.req.param("id"), input),
    );
  });

  routes.delete("/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    return context.json(
      await service.deleteTask(authorization, context.req.param("id")),
    );
  });

  return routes;
};
