import {
  and,
  asc,
  desc,
  eq,
  gte,
  inArray,
  isNull,
  lte,
  lt,
  max,
  type SQL,
  sql,
} from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import {
  DEFAULT_PROJECT_COLUMNS,
  ensureDefaultProjectColumns,
} from "../column-bootstrap.js";
import { resolveTaskerProjectAccess } from "../current-project-membership.js";
import { lockTarget } from "../database/lock-target.js";
import type { TaskerDatabase } from "../database/session-store.js";
import { resolveLockedAssignee } from "../database/authority.js";
import {
  activityTable,
  columnTable,
  externalLinkTable,
  labelTable,
  liaProjectTable,
  liaUserTable,
  projectSettingsTable,
  taskRelationTable,
  taskTable,
} from "../database/schema.js";
import { deriveTaskKey } from "../task-settings/service.js";
import {
  acquireProjectTransactionLocks,
  withProjectTransaction,
  withProjectWriteTransaction,
} from "../project-transaction-lock.js";
import {
  createEligibleTaskNotifications,
  createMentionNotifications,
  type NotificationCreatedListener,
} from "../notification/service.js";
import {
  emitTaskerStructuredLogBestEffort,
  emitTaskerStructuredLog,
  runTaskerBestEffort,
  type TaskerStructuredLogWriter,
} from "../observability.js";
import { acquireTaskNumberAllocationLock } from "../task-numbering-lock.js";
import type {
  BulkTaskInput,
  CreateTaskInput,
  TaskBoardResponse,
  TaskListOptions,
  UpdateTaskInput,
  TaskView,
} from "./routes.js";
import { countTaskDescendants, deriveTaskHierarchy } from "./hierarchy.js";
import { assertTaskPriority } from "./priority.js";
import {
  snapshotTaskPatch, taskTransactionDatabase,
  type TaskFieldPatch, type TaskWriteResult, type TaskWriteTransaction,
} from "./write-unit.js";
import {
  DrizzleTaskMoveExecutor,
  type MoveTaskInput,
} from "./move.js";
import type { MoveTaskResponse } from "./routes.js";

export type NativeTaskBoardOptions = TaskListOptions & Required<
  Pick<TaskListOptions, "page" | "limit" | "includeDescription">
>;
export type NativeTaskBoardView = TaskBoardResponse & {
  data: TaskBoardResponse["data"] & { unmappedTasks: TaskView[] };
};

const isoDate = (value: Date | null): string | null =>
  value ? value.toISOString() : null;

const assigneeActivityData = (
  previous: { id: string | null; name: string | null },
  next: { id: string | null; name: string | null },
  actorUserId: string,
) => ({
  oldAssignee: previous.name,
  oldAssigneeId: previous.id,
  newAssigneeId: next.id,
  newAssignee: next.name,
  isSelfAssigned: next.id !== null && next.id === actorUserId,
});

const priorityCaseExpr = sql<number>`CASE
  WHEN ${taskTable.priority} = 'urgent' THEN 4
  WHEN ${taskTable.priority} = 'high' THEN 3
  WHEN ${taskTable.priority} = 'medium' THEN 2
  WHEN ${taskTable.priority} = 'low' THEN 1
  ELSE 0
END`;

const orderBy = (
  sortBy: TaskListOptions["sortBy"],
  sortOrder: TaskListOptions["sortOrder"],
): SQL => {
  const direction = sortOrder === "desc" ? desc : asc;
  switch (sortBy) {
    case "createdAt":
      return direction(taskTable.createdAt);
    case "priority":
      return direction(priorityCaseExpr);
    case "dueDate":
      return direction(taskTable.dueDate);
    case "title":
      return direction(taskTable.title);
    case "number":
      return direction(taskTable.number);
    default:
      return direction(taskTable.position);
  }
};

const selectedTaskFields = {
  id: taskTable.id,
  title: taskTable.title,
  number: taskTable.number,
  description: taskTable.description,
  status: taskTable.status,
  priority: taskTable.priority,
  startDate: taskTable.startDate,
  dueDate: taskTable.dueDate,
  position: taskTable.position,
  createdAt: taskTable.createdAt,
  userId: taskTable.userId,
  assigneeName: liaUserTable.displayName,
  assigneeId: liaUserTable.id,
};

// Board and list cards never render the rich task description. Keep a
// projection that leaves the large text column in Postgres; the task detail
// route still selects the complete record when a user opens a task.
const selectedTaskSummaryFields = {
  id: taskTable.id,
  title: taskTable.title,
  number: taskTable.number,
  status: taskTable.status,
  priority: taskTable.priority,
  startDate: taskTable.startDate,
  dueDate: taskTable.dueDate,
  position: taskTable.position,
  createdAt: taskTable.createdAt,
  userId: taskTable.userId,
  assigneeName: liaUserTable.displayName,
  assigneeId: liaUserTable.id,
};

type SelectedTask = {
  id: string;
  title: string;
  number: number | null;
  description?: string | null;
  status: string;
  priority: string | null;
  startDate: Date | null;
  dueDate: Date | null;
  position: number | null;
  createdAt: Date;
  userId: string | null;
  assigneeName: string | null;
  assigneeId: string | null;
};

type PlannedTaskActivity = {
  type: string;
  eventData: Record<string, unknown>;
};

type TaskMutationAfter = (
  database: TaskerDatabase,
  context: TaskerAuthorizationContext,
  existingTask: TaskView,
  updatedTask: TaskView,
  collectNotificationRecipients: (ids: readonly string[]) => void,
) => Promise<void>;

type PlannedTaskMutation = {
  values: Partial<typeof taskTable.$inferInsert>;
  viewPatch: Partial<TaskView>;
  activities: PlannedTaskActivity[];
  afterMutation?: TaskMutationAfter;
};

const taskView = (
  task: SelectedTask,
  context: TaskerAuthorizationContext,
  labels: TaskView["labels"] = [],
  externalLinks: TaskView["externalLinks"] = [],
): TaskView => ({
  ...task,
  description: task.description ?? null,
  startDate: isoDate(task.startDate),
  dueDate: isoDate(task.dueDate),
  createdAt: task.createdAt.toISOString(),
  assigneeImage: null,
  projectId: context.projectPublicId,
  labels,
  externalLinks,
});

const prepareTaskCreate = (supplied: CreateTaskInput) => {
  const input = { ...supplied };
  const priority = assertTaskPriority(input.priority);
  const startDate = input.startDate ? new Date(input.startDate) : null;
  const dueDate = input.dueDate ? new Date(input.dueDate) : null;
  if (startDate && Number.isNaN(startDate.getTime())) {
    throw new HTTPException(400, { message: "Invalid task start date" });
  }
  if (dueDate && Number.isNaN(dueDate.getTime())) {
    throw new HTTPException(400, { message: "Invalid task due date" });
  }
  return { input, priority, startDate, dueDate };
};

export class DrizzleTaskService {
  private readonly moveExecutor: DrizzleTaskMoveExecutor;

  constructor(
    private readonly database: TaskerDatabase,
    private readonly onNotificationsCreated?: NotificationCreatedListener,
    moveEnabled = false,
    private readonly emitStructuredLog: TaskerStructuredLogWriter =
      emitTaskerStructuredLog,
  ) {
    this.moveExecutor = new DrizzleTaskMoveExecutor(
      database,
      moveEnabled,
      (moveDatabase, destinationContext, taskId) =>
        this.getTaskFromDatabase(
          moveDatabase,
          destinationContext,
          taskId,
          false,
          true,
        ),
      this.emitStructuredLog,
    );
  }

  private emitNotificationInvalidation(
    scope: Pick<
      TaskerAuthorizationContext,
      "organizationPublicId" | "projectPublicId"
    >,
    recipientUserIds: ReadonlySet<string>,
  ): void {
    if (recipientUserIds.size === 0) return;
    runTaskerBestEffort(() =>
      this.onNotificationsCreated?.({
        organizationPublicId: scope.organizationPublicId,
        projectPublicId: scope.projectPublicId,
        recipientUserIds: [...recipientUserIds],
      }),
    );
  }

  private async resolveAssignee(
    context: TaskerAuthorizationContext,
    requestedUserId: string | null | undefined,
    database: TaskerDatabase = this.database,
  ): Promise<{ id: string | null; name: string | null }> {
    const userId = requestedUserId?.trim() || null;
    if (!userId) return { id: null, name: null };
    const [assignee] = await resolveLockedAssignee(database, context, userId);
    if (!assignee) {
      throw new HTTPException(400, {
        message: "Task assignee is not an active member of this Lia project",
      });
    }
    return assignee;
  }

  private async mutateTaskInDatabase(
    database: TaskerDatabase,
    liveContext: TaskerAuthorizationContext,
    taskId: string,
    prepare: (
      database: TaskerDatabase,
      context: TaskerAuthorizationContext,
      existingTask: TaskView,
    ) => Promise<PlannedTaskMutation>,
    beforeWrite: () => void = () => {},
  ): Promise<TaskWriteResult> {
    const notificationRecipients = new Set<string>();
    let notificationCount = 0;
    const collectNotificationRecipients = (ids: readonly string[]) => {
      notificationCount += ids.length;
      for (const id of ids) notificationRecipients.add(id);
    };
    const existingTask = await this.getTaskFromDatabase(
      database,
      liveContext,
      taskId,
      true,
    );
    const plan = await prepare(database, liveContext, existingTask);
    const changed = Object.entries(plan.viewPatch).some(
      ([key, value]) => existingTask[key as keyof TaskView] !== value,
    );
    if (!changed) {
      return {
        task: existingTask,
        changed: false,
        activityIds: [],
        notificationRecipientIds: [],
        notificationCount: 0,
      };
    }
    beforeWrite();
    const [updated] = await database
      .update(taskTable)
      .set(plan.values)
      .where(
        and(
          eq(taskTable.id, taskId),
          eq(taskTable.projectId, liveContext.projectInternalId),
        ),
      )
      .returning({ id: taskTable.id });
    if (!updated) {
      throw new HTTPException(404, { message: "Task not found" });
    }
    let activityIds: string[] = [];
    if (plan.activities.length > 0) {
      const insertedActivities = await database
        .insert(activityTable)
        .values(
          plan.activities.map((activity) => ({
            taskId,
            type: activity.type,
            userId: liveContext.userId,
            eventData: activity.eventData,
          })),
        )
        .returning({ id: activityTable.id });
      activityIds = insertedActivities.map(({ id }) => id);
    }
    const updatedTask = { ...existingTask, ...plan.viewPatch };
    await plan.afterMutation?.(
      database,
      liveContext,
      existingTask,
      updatedTask,
      collectNotificationRecipients,
    );
    return {
      task: updatedTask,
      changed: true,
      activityIds,
      notificationRecipientIds: [...notificationRecipients],
      notificationCount,
    };
  }

  private async mutateTask(
    context: TaskerAuthorizationContext,
    taskId: string,
    prepare: (
      database: TaskerDatabase,
      context: TaskerAuthorizationContext,
      existingTask: TaskView,
    ) => Promise<PlannedTaskMutation>,
  ): Promise<TaskView> {
    const startedAt = Date.now();
    const result = await withProjectWriteTransaction(
      this.database,
      context,
      (database, liveContext) =>
        this.mutateTaskInDatabase(database, liveContext, taskId, prepare),
    );
    this.emitNotificationInvalidation(
      context,
      new Set(result.notificationRecipientIds),
    );
    if (result.changed) {
      emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
        event: "tasker.mutation.committed",
        operation: "task.update",
        projectPublicId: context.projectPublicId,
        taskCount: 1,
        activityCount: result.activityIds.length,
        notificationCount: result.notificationCount,
        elapsedMs: Date.now() - startedAt,
      });
    }
    return result.task;
  }

  private async updateTaskFields(
    context: TaskerAuthorizationContext,
    taskId: string,
    values: Partial<typeof taskTable.$inferInsert>,
    viewPatch: Partial<TaskView>,
    activityType: string,
    eventData: (existingTask: TaskView) => Record<string, unknown>,
    afterMutation?: TaskMutationAfter,
  ): Promise<TaskView> {
    return this.mutateTask(
      context,
      taskId,
      async (_database, _liveContext, existingTask) => ({
        values,
        viewPatch,
        activities: [{ type: activityType, eventData: eventData(existingTask) }],
        ...(afterMutation ? { afterMutation } : {}),
      }),
    );
  }

  private async getTaskFromDatabase(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
    taskId: string,
    lockForUpdate = false,
    includeMountedProjection = false,
  ): Promise<TaskView> {
    const query = database
      .select(selectedTaskFields)
      .from(taskTable)
      .leftJoin(liaUserTable, eq(taskTable.userId, liaUserTable.id))
      .where(
        and(
          eq(taskTable.id, taskId),
          eq(taskTable.projectId, context.projectInternalId),
        ),
      )
      .limit(1);
    const [task] = lockForUpdate
      ? await query.for("update", { of: lockTarget(taskTable) })
      : await query;
    if (!task) {
      throw new HTTPException(404, { message: "Task not found" });
    }
    if (!includeMountedProjection) return taskView(task, context);

    const [labels, externalLinks, subtaskRelations] = await Promise.all([
      database
        .select({
          id: labelTable.id,
          name: labelTable.name,
          color: labelTable.color,
        })
        .from(labelTable)
        .where(
          and(
            eq(labelTable.taskId, taskId),
            eq(labelTable.projectId, context.projectInternalId),
          ),
        ),
      database
        .select({
          id: externalLinkTable.id,
          taskId: externalLinkTable.taskId,
          integrationId: externalLinkTable.integrationId,
          resourceType: externalLinkTable.resourceType,
          externalId: externalLinkTable.externalId,
          url: externalLinkTable.url,
          title: externalLinkTable.title,
          metadata: externalLinkTable.metadata,
        })
        .from(externalLinkTable)
        .where(eq(externalLinkTable.taskId, taskId)),
      database
        .select({
          sourceTaskId: taskRelationTable.sourceTaskId,
          targetTaskId: taskRelationTable.targetTaskId,
        })
        .from(taskRelationTable)
        .innerJoin(
          taskTable,
          eq(taskRelationTable.sourceTaskId, taskTable.id),
        )
        .where(
          and(
            eq(taskRelationTable.relationType, "subtask"),
            eq(taskTable.projectId, context.projectInternalId),
          ),
        )
        .orderBy(
          asc(taskRelationTable.createdAt),
          asc(taskRelationTable.id),
        ),
    ]);
    const hierarchy = deriveTaskHierarchy(subtaskRelations).get(taskId) ?? {
      parentTaskId: null,
      subtaskDepth: 0,
    };
    return {
      ...taskView(task, context, labels, externalLinks),
      ...hierarchy,
      descendantCount: countTaskDescendants(taskId, subtaskRelations),
    };
  }

  private async listProjectTasksFromDatabase(
    database: TaskerDatabase,
    liveContext: TaskerAuthorizationContext,
    options: TaskListOptions,
    native = false,
    beforeWrite: () => void = () => {},
  ): Promise<NativeTaskBoardView> {
    if (liveContext.membershipRole !== "viewer") {
      await ensureDefaultProjectColumns(
        database,
        liveContext.projectInternalId,
        beforeWrite,
      );
    }

    const [project] = await database
      .select({
        id: liaProjectTable.id,
        name: liaProjectTable.name,
        projectPublicId: liaProjectTable.projectPublicId,
        description: liaProjectTable.description,
        taskKey: projectSettingsTable.taskKey,
      })
      .from(liaProjectTable)
      .leftJoin(
        projectSettingsTable,
        eq(projectSettingsTable.projectId, liaProjectTable.id),
      )
      .where(
        and(
          eq(liaProjectTable.id, liveContext.projectInternalId),
          eq(
            liaProjectTable.organizationId,
            liveContext.organizationInternalId,
          ),
          eq(liaProjectTable.status, "active"),
        ),
      )
      .limit(1);

    if (!project) {
      throw new HTTPException(404, { message: "Project not found" });
    }

    const conditions = [eq(taskTable.projectId, liveContext.projectInternalId)];
    if (options.status) conditions.push(eq(taskTable.status, options.status));
    if (options.priority) {
      conditions.push(eq(taskTable.priority, options.priority));
    }
    if (options.assigneeId) {
      conditions.push(eq(taskTable.userId, options.assigneeId));
    }
    if (options.dueBefore) {
      conditions.push(
        native
          ? // UTC civil-day upper bound, including PostgreSQL year10000 as the
            // exclusive end of 9999-12-31. No session-timezone/DST arithmetic.
            lt(
              taskTable.dueDate,
              sql`((${options.dueBefore}::date + 1)::timestamp at time zone 'UTC')`,
            )
          : lte(taskTable.dueDate, new Date(options.dueBefore)),
      );
    }
    if (options.dueAfter) {
      conditions.push(gte(taskTable.dueDate, new Date(options.dueAfter)));
    }
    const where = and(...conditions);

    const [{ count }] = await database
      .select({ count: sql<number>`count(*)` })
      .from(taskTable)
      .where(where);
    const total = Number(count ?? 0);
    const usePagination = options.page != null || options.limit != null;
    const page = options.page && options.page > 0 ? options.page : 1;
    const pageSize =
      options.limit && options.limit > 0 ? Math.min(options.limit, 100) : 50;
    const nativeOffset = native ? ((BigInt(page) - 1n) * BigInt(pageSize)).toString() : undefined;
    const offset = native ? sql.placeholder("nativeReadOffset") : (page - 1) * pageSize;

    let selectedTasks: SelectedTask[];
    if (options.includeDescription === false) {
      const taskQuery = database
        .select(selectedTaskSummaryFields)
        .from(taskTable)
        .leftJoin(liaUserTable, eq(taskTable.userId, liaUserTable.id))
        .where(where)
        .orderBy(
          orderBy(options.sortBy ?? "position", options.sortOrder ?? "asc"),
          ...(native ? [asc(taskTable.id)] : []),
        );
      selectedTasks = usePagination
        ? native
          ? await taskQuery.limit(pageSize).offset(offset).execute({ nativeReadOffset: nativeOffset })
          : await taskQuery.limit(pageSize).offset(offset)
        : await taskQuery;
    } else {
      const taskQuery = database
        .select(selectedTaskFields)
        .from(taskTable)
        .leftJoin(liaUserTable, eq(taskTable.userId, liaUserTable.id))
        .where(where)
        .orderBy(
          orderBy(options.sortBy ?? "position", options.sortOrder ?? "asc"),
          ...(native ? [asc(taskTable.id)] : []),
        );
      selectedTasks = usePagination
        ? native
          ? await taskQuery.limit(pageSize).offset(offset).execute({ nativeReadOffset: nativeOffset })
          : await taskQuery.limit(pageSize).offset(offset)
        : await taskQuery;
    }
    const taskIds = selectedTasks.map((task) => task.id);

    const [labels, externalLinks, subtaskRelations] =
      taskIds.length > 0
        ? await Promise.all([
            database
              .select({
                id: labelTable.id,
                name: labelTable.name,
                color: labelTable.color,
                taskId: labelTable.taskId,
              })
              .from(labelTable)
              .where(inArray(labelTable.taskId, taskIds)),
            database
              .select()
              .from(externalLinkTable)
              .where(inArray(externalLinkTable.taskId, taskIds)),
            database
              .select({
                sourceTaskId: taskRelationTable.sourceTaskId,
                targetTaskId: taskRelationTable.targetTaskId,
              })
              .from(taskRelationTable)
              .innerJoin(
                taskTable,
                eq(taskRelationTable.sourceTaskId, taskTable.id),
              )
              .where(
                and(
                  eq(taskRelationTable.relationType, "subtask"),
                  ...(native
                    ? [
                        inArray(
                          taskRelationTable.targetTaskId,
                          database
                            .select({ id: taskTable.id })
                            .from(taskTable)
                            .where(
                              eq(
                                taskTable.projectId,
                                liveContext.projectInternalId,
                              ),
                            ),
                        ),
                      ]
                    : []),
                  eq(taskTable.projectId, liveContext.projectInternalId),
                ),
              )
              .orderBy(
                asc(taskRelationTable.createdAt),
                asc(taskRelationTable.id),
              ),
          ])
        : [[], [], []];

    const labelsByTask = new Map<string, TaskView["labels"]>();
    for (const label of labels) {
      if (!label.taskId) continue;
      const taskLabels = labelsByTask.get(label.taskId) ?? [];
      taskLabels.push({ id: label.id, name: label.name, color: label.color });
      labelsByTask.set(label.taskId, taskLabels);
    }
    const externalLinksByTask = new Map<string, TaskView["externalLinks"]>();
    for (const link of externalLinks) {
      const taskLinks = externalLinksByTask.get(link.taskId) ?? [];
      taskLinks.push(link);
      externalLinksByTask.set(link.taskId, taskLinks);
    }

    const hierarchyByTask = deriveTaskHierarchy(subtaskRelations);
    const tasks = selectedTasks.map((task) => ({
      ...taskView(
        task,
        liveContext,
        labelsByTask.get(task.id) ?? [],
        externalLinksByTask.get(task.id) ?? [],
      ),
      ...(hierarchyByTask.get(task.id) ?? {
        parentTaskId: null,
        subtaskDepth: 0,
      }),
    }));
    const projectColumns = await database
      .select({
        id: columnTable.id,
        name: columnTable.name,
        slug: columnTable.slug,
        icon: columnTable.icon,
        isFinal: columnTable.isFinal,
      })
      .from(columnTable)
      .where(eq(columnTable.projectId, liveContext.projectInternalId))
      .orderBy(
        asc(columnTable.position),
        ...(native ? [asc(columnTable.id)] : []),
      );
    const visibleColumns =
      projectColumns.length > 0 || liveContext.membershipRole !== "viewer"
        ? projectColumns
        : DEFAULT_PROJECT_COLUMNS.map((column) => ({
            ...column,
            id: column.slug,
            icon: null,
          }));

    return {
      data: {
        id: project.projectPublicId,
        name: project.name,
        slug:
          project.taskKey ??
          deriveTaskKey(project.name, liveContext.projectPublicId),
        icon: "Kanban",
        description: project.description,
        isPublic: false,
        workspaceId: liveContext.organizationPublicId,
        columns: visibleColumns.map((column) => ({
          id: column.slug,
          slug: column.slug,
          name: column.name,
          icon: column.icon,
          isFinal: column.isFinal,
          tasks: tasks.filter(
            (task) =>
              task.status === column.slug &&
              (!native ||
                (task.status !== "planned" && task.status !== "archived")),
          ),
        })),
        archivedTasks: tasks.filter((task) => task.status === "archived"),
        plannedTasks: tasks.filter((task) => task.status === "planned"),
        unmappedTasks: native
          ? tasks.filter(
              (task) =>
                task.status !== "planned" &&
                task.status !== "archived" &&
                !visibleColumns.some((column) => column.slug === task.status),
            )
          : [],
      },
      pagination: usePagination
        ? {
            total,
            page,
            pageSize,
            totalPages: Math.max(1, Math.ceil(total / pageSize)),
          }
        : {
            total,
            page: 1,
            pageSize: total,
            totalPages: 1,
          },
    };
  }

  async listProjectTasks(
    context: TaskerAuthorizationContext,
    options: TaskListOptions = {},
  ): Promise<TaskBoardResponse> {
    return withProjectTransaction(
      this.database,
      context,
      "read",
      async (database, liveContext) => {
        const result = await this.listProjectTasksFromDatabase(
          database,
          liveContext,
          options,
        );
        // Preserve the legacy response shape and unbounded defaults.
        const { unmappedTasks: _nativeOnly, ...data } = result.data;
        return { ...result, data };
      },
    );
  }

  async listProjectTasksInTransaction(
    transaction: TaskWriteTransaction,
    context: TaskerAuthorizationContext,
    options: NativeTaskBoardOptions,
    beforeWrite: () => void = () => {},
  ): Promise<NativeTaskBoardView> {
    return this.listProjectTasksFromDatabase(
      taskTransactionDatabase(transaction),
      context,
      options,
      true,
      beforeWrite,
    );
  }

  private async createTaskInDatabase(
    database: TaskerDatabase,
    liveContext: TaskerAuthorizationContext,
    prepared: ReturnType<typeof prepareTaskCreate>,
    beforeWrite: () => void = () => {},
  ): Promise<TaskWriteResult> {
    const { input, priority, startDate, dueDate } = prepared;
    const notificationRecipients = new Set<string>();
    let notificationCount = 0;
    const [column] = await database
      .select({ id: columnTable.id })
      .from(columnTable)
      .where(
        and(
          eq(columnTable.projectId, liveContext.projectInternalId),
          eq(columnTable.slug, input.status),
        ),
      )
      .limit(1)
      .for("share", { of: lockTarget(columnTable) });
    if (!column && input.status !== "planned" && input.status !== "archived") {
      throw new HTTPException(400, {
        message: `Invalid task status: ${input.status}`,
      });
    }
    const assignee = await this.resolveAssignee(
      liveContext,
      input.userId,
      database,
    );
    await acquireTaskNumberAllocationLock(
      database,
      liveContext.projectInternalId,
    );
    const [{ maxNumber }] = await database
      .select({ maxNumber: max(taskTable.number) })
      .from(taskTable)
      .where(eq(taskTable.projectId, liveContext.projectInternalId));
    const [{ maxPosition }] = await database
      .select({ maxPosition: max(taskTable.position) })
      .from(taskTable)
      .where(
        and(
          eq(taskTable.projectId, liveContext.projectInternalId),
          column
            ? eq(taskTable.columnId, column.id)
            : eq(taskTable.status, input.status),
        ),
      );

    beforeWrite();
    const [createdTask] = await database
      .insert(taskTable)
      .values({
        projectId: liveContext.projectInternalId,
        position: Number(maxPosition ?? 0) + 1,
        number: Number(maxNumber ?? 0) + 1,
        userId: assignee.id,
        title: input.title,
        description: input.description,
        status: input.status,
        columnId: column?.id ?? null,
        priority,
        startDate,
        dueDate,
      })
      .returning({
        id: taskTable.id,
        title: taskTable.title,
        number: taskTable.number,
        description: taskTable.description,
        status: taskTable.status,
        priority: taskTable.priority,
        startDate: taskTable.startDate,
        dueDate: taskTable.dueDate,
        position: taskTable.position,
        createdAt: taskTable.createdAt,
        userId: taskTable.userId,
      });

    if (!createdTask) {
      throw new HTTPException(500, { message: "Failed to create task" });
    }

    const createdActivities = await database
      .insert(activityTable)
      .values({
        taskId: createdTask.id,
        type: "created",
        userId: liveContext.userId,
        content: null,
        eventData: {
          projectId: liveContext.projectPublicId,
          title: createdTask.title,
          status: createdTask.status,
        },
      })
      .returning({ id: activityTable.id });

    await createEligibleTaskNotifications(database, liveContext, {
      recipientIds: assignee.id ? [assignee.id] : [],
      taskId: createdTask.id,
      type: "task_created",
      eventData: {
        taskTitle: createdTask.title,
        projectId: liveContext.projectPublicId,
        workspaceId: liveContext.organizationPublicId,
      },
      onCreated: (ids) => {
        notificationCount += ids.length;
        for (const id of ids) notificationRecipients.add(id);
      },
    });

    const task = taskView(
      {
        ...createdTask,
        assigneeName: assignee.name,
        assigneeId: assignee.id,
      },
      liveContext,
    );
    return {
      task,
      changed: true,
      activityIds: createdActivities.map(({ id }) => id),
      notificationRecipientIds: [...notificationRecipients],
      notificationCount,
    };
  }

  async createTask(
    context: TaskerAuthorizationContext,
    input: CreateTaskInput,
  ): Promise<TaskView> {
    const startedAt = Date.now();
    const prepared = prepareTaskCreate(input);
    const result = await withProjectWriteTransaction(
      this.database,
      context,
      (database, liveContext) =>
        this.createTaskInDatabase(database, liveContext, prepared),
    );
    this.emitNotificationInvalidation(
      context,
      new Set(result.notificationRecipientIds),
    );
    emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
      event: "tasker.mutation.committed",
      operation: "task.create",
      projectPublicId: context.projectPublicId,
      taskCount: 1,
      activityCount: result.activityIds.length,
      notificationCount: result.notificationCount,
      elapsedMs: Date.now() - startedAt,
    });
    return result.task;
  }

  /** Caller already holds project/actor/credential locks. No transaction or effects here. */
  async createTaskInTransaction(
    transaction: TaskWriteTransaction,
    context: TaskerAuthorizationContext,
    input: CreateTaskInput,
    beforeWrite: () => void = () => {},
  ): Promise<TaskWriteResult> {
    const database = taskTransactionDatabase(transaction);
    const liveContext = { ...context };
    const prepared = prepareTaskCreate(input);
    if (prepared.input.status === "to-do") {
      await ensureDefaultProjectColumns(
        database,
        liveContext.projectInternalId,
        beforeWrite,
      );
    }
    return this.createTaskInDatabase(database, liveContext, prepared, beforeWrite);
  }

  /** Complete receipt projection, on the same connection and within the same commit. */
  async getTaskInTransaction(
    transaction: TaskWriteTransaction,
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<TaskView> {
    return this.getTaskFromDatabase(
      taskTransactionDatabase(transaction),
      { ...context },
      taskId,
      false,
      true,
    );
  }

  async updateTaskStatus(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { status: string },
  ): Promise<TaskView> {
    return this.mutateTask(
      context,
      taskId,
      async (database, liveContext, existingTask) => {
        const [column] = await database
          .select({ id: columnTable.id })
          .from(columnTable)
          .where(
            and(
              eq(columnTable.projectId, liveContext.projectInternalId),
              eq(columnTable.slug, input.status),
            ),
          )
          .limit(1)
          .for("share");
        if (!column && input.status !== "planned" && input.status !== "archived") {
          throw new HTTPException(400, {
            message: `Invalid task status: ${input.status}`,
          });
        }
        return {
          values: { status: input.status, columnId: column?.id ?? null },
          viewPatch: { status: input.status },
          activities: [
            {
              type: "status_changed",
              eventData: {
                oldStatus: existingTask.status,
                newStatus: input.status,
              },
            },
          ],
          afterMutation: async (
            notificationDatabase,
            notificationContext,
            previousTask,
            updatedTask,
            collectNotificationRecipients,
          ) => {
            await createEligibleTaskNotifications(
              notificationDatabase,
              notificationContext,
              {
                recipientIds: updatedTask.assigneeId
                  ? [updatedTask.assigneeId]
                  : [],
                taskId,
                type: "task_status_changed",
                eventData: {
                  taskTitle: updatedTask.title,
                  oldStatus: previousTask.status,
                  newStatus: updatedTask.status,
                  projectId: notificationContext.projectPublicId,
                  workspaceId: notificationContext.organizationPublicId,
                },
                onCreated: collectNotificationRecipients,
              },
            );
          },
        };
      },
    );
  }

  async updateTaskTitle(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { title: string },
  ): Promise<TaskView> {
    return this.updateTaskFields(
      context,
      taskId,
      { title: input.title },
      { title: input.title },
      "title_changed",
      (existingTask) => ({
        oldTitle: existingTask.title,
        newTitle: input.title,
      }),
    );
  }

  async updateTaskDescription(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { description: string },
  ): Promise<TaskView> {
    return this.updateTaskFields(
      context,
      taskId,
      { description: input.description },
      { description: input.description },
      "description_changed",
      (existingTask) => ({
        oldDescription: existingTask.description,
        newDescription: input.description,
      }),
      async (
        database,
        liveContext,
        existingTask,
        updatedTask,
        collectNotificationRecipients,
      ) => {
        await createMentionNotifications(database, liveContext, {
          taskId,
          taskTitle: updatedTask.title,
          previousContent: existingTask.description,
          content: updatedTask.description,
          onCreated: collectNotificationRecipients,
        });
      },
    );
  }

  async updateTaskPriority(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { priority: string },
  ): Promise<TaskView> {
    const priority = assertTaskPriority(input.priority);
    return this.updateTaskFields(
      context,
      taskId,
      { priority },
      { priority },
      "priority_changed",
      (existingTask) => ({
        oldPriority: existingTask.priority,
        newPriority: priority,
      }),
    );
  }

  async updateTaskDueDate(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { dueDate?: string | null },
  ): Promise<TaskView> {
    const dueDate = input.dueDate ? new Date(input.dueDate) : null;
    if (dueDate && Number.isNaN(dueDate.getTime())) {
      throw new HTTPException(400, { message: "Invalid task due date" });
    }
    return this.updateTaskFields(
      context,
      taskId,
      { dueDate },
      { dueDate: isoDate(dueDate) },
      "due_date_changed",
      (existingTask) => ({
        oldDueDate: existingTask.dueDate,
        newDueDate: isoDate(dueDate),
      }),
    );
  }

  async updateTaskAssignee(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: { userId: string | null },
  ): Promise<TaskView> {
    return this.mutateTask(
      context,
      taskId,
      async (database, liveContext, existingTask) => {
        const assignee = await this.resolveAssignee(
          liveContext,
          input.userId,
          database,
        );
        return {
          values: { userId: assignee.id },
          viewPatch: {
            userId: assignee.id,
            assigneeId: assignee.id,
            assigneeName: assignee.name,
          },
          activities: [
            {
              type: assignee.id ? "assignee_changed" : "unassigned",
              eventData: assigneeActivityData(
                {
                  id: existingTask.assigneeId,
                  name: existingTask.assigneeName,
                },
                assignee,
                liveContext.userId,
              ),
            },
          ],
          afterMutation: async (
            notificationDatabase,
            notificationContext,
            _previousTask,
            updatedTask,
            collectNotificationRecipients,
          ) => {
            await createEligibleTaskNotifications(
              notificationDatabase,
              notificationContext,
              {
                recipientIds: assignee.id ? [assignee.id] : [],
                taskId,
                type: "task_assignee_changed",
                eventData: {
                  taskTitle: updatedTask.title,
                  projectId: notificationContext.projectPublicId,
                  workspaceId: notificationContext.organizationPublicId,
                },
                onCreated: collectNotificationRecipients,
              },
            );
          },
        };
      },
    );
  }

  private async prepareTaskFieldPatch(
    database: TaskerDatabase,
    liveContext: TaskerAuthorizationContext,
    taskId: string,
    existingTask: TaskView,
    input: TaskFieldPatch,
  ): Promise<PlannedTaskMutation> {
    const values: PlannedTaskMutation["values"] = {};
    const viewPatch: Partial<TaskView> = {};
    if ("status" in input) {
      const [column] = await database
        .select({ id: columnTable.id })
        .from(columnTable)
        .where(
          and(
            eq(columnTable.projectId, liveContext.projectInternalId),
            eq(columnTable.slug, input.status!),
          ),
        )
        .limit(1)
        .for("share", { of: lockTarget(columnTable) });
      if (
        !column &&
        input.status !== "planned" &&
        input.status !== "archived"
      ) {
        throw new HTTPException(400, {
          message: `Invalid task status: ${input.status}`,
        });
      }
      values.status = viewPatch.status = input.status!;
      values.columnId = column?.id ?? null;
    }
    if ("userId" in input) {
      const assignee = await this.resolveAssignee(
        liveContext,
        input.userId,
        database,
      );
      values.userId = viewPatch.userId = viewPatch.assigneeId = assignee.id;
      viewPatch.assigneeName = assignee.name;
    }
    if ("title" in input) values.title = viewPatch.title = input.title!;
    if ("description" in input)
      values.description = viewPatch.description = input.description!;
    if ("priority" in input)
      values.priority = viewPatch.priority = assertTaskPriority(input.priority);
    if ("position" in input)
      values.position = viewPatch.position = input.position!;
    for (const key of ["dueDate", "startDate"] as const) {
      if (!(key in input)) continue;
      const date = input[key] ? new Date(input[key]!) : null;
      if (date && !Number.isFinite(date.getTime())) {
        throw new HTTPException(400, { message: "Invalid task date" });
      }
      values[key] = date;
      viewPatch[key] = isoDate(date);
    }
    const updated = { ...existingTask, ...viewPatch };
    const activities: PlannedTaskActivity[] = [];
    const add = (
      changed: boolean,
      type: string,
      eventData: Record<string, unknown>,
    ) => {
      if (changed) activities.push({ type, eventData });
    };
    add(existingTask.title !== updated.title, "title_changed", {
      oldTitle: existingTask.title,
      newTitle: updated.title,
    });
    add(
      existingTask.description !== updated.description,
      "description_changed",
      {
        oldDescription: existingTask.description,
        newDescription: updated.description,
      },
    );
    add(existingTask.status !== updated.status, "status_changed", {
      oldStatus: existingTask.status,
      newStatus: updated.status,
    });
    add(existingTask.priority !== updated.priority, "priority_changed", {
      oldPriority: existingTask.priority,
      newPriority: updated.priority,
    });
    add(
      existingTask.assigneeId !== updated.assigneeId,
      updated.assigneeId ? "assignee_changed" : "unassigned",
      assigneeActivityData(
        { id: existingTask.assigneeId, name: existingTask.assigneeName },
        { id: updated.assigneeId, name: updated.assigneeName },
        liveContext.userId,
      ),
    );
    add(existingTask.dueDate !== updated.dueDate, "due_date_changed", {
      oldDueDate: existingTask.dueDate,
      newDueDate: updated.dueDate,
    });
    add(existingTask.startDate !== updated.startDate, "start_date_changed", {
      oldStartDate: existingTask.startDate,
      newStartDate: updated.startDate,
    });
    add(existingTask.position !== updated.position, "position_changed", {
      oldPosition: existingTask.position,
      newPosition: updated.position,
    });
    return {
      values,
      viewPatch,
      activities,
      afterMutation: async (
        notificationDatabase,
        notificationContext,
        previousTask,
        updatedTask,
        collectNotificationRecipients,
      ) => {
        if (previousTask.description !== updatedTask.description) {
          await createMentionNotifications(
            notificationDatabase,
            notificationContext,
            {
              taskId,
              taskTitle: updatedTask.title,
              previousContent: previousTask.description,
              content: updatedTask.description,
              onCreated: collectNotificationRecipients,
            },
          );
        }
        if (previousTask.assigneeId !== updatedTask.assigneeId) {
          await createEligibleTaskNotifications(
            notificationDatabase,
            notificationContext,
            {
              recipientIds: updatedTask.assigneeId
                ? [updatedTask.assigneeId]
                : [],
              taskId,
              type: "task_assignee_changed",
              eventData: {
                taskTitle: updatedTask.title,
                projectId: notificationContext.projectPublicId,
                workspaceId: notificationContext.organizationPublicId,
              },
              onCreated: collectNotificationRecipients,
            },
          );
        }
        if (previousTask.status !== updatedTask.status) {
          await createEligibleTaskNotifications(
            notificationDatabase,
            notificationContext,
            {
              recipientIds: updatedTask.assigneeId
                ? [updatedTask.assigneeId]
                : [],
              taskId,
              type: "task_status_changed",
              eventData: {
                taskTitle: updatedTask.title,
                oldStatus: previousTask.status,
                newStatus: updatedTask.status,
                projectId: notificationContext.projectPublicId,
                workspaceId: notificationContext.organizationPublicId,
              },
              onCreated: collectNotificationRecipients,
            },
          );
        }
      },
    };
  }

  /** Presence is preserved; merge only after locking the current task row. */
  async patchTaskInTransaction(
    transaction: TaskWriteTransaction,
    context: TaskerAuthorizationContext,
    taskId: string,
    input: TaskFieldPatch,
    beforeWrite: () => void = () => {},
  ): Promise<TaskWriteResult> {
    const database = taskTransactionDatabase(transaction);
    const liveContext = { ...context };
    const patch = snapshotTaskPatch(input);
    return this.mutateTaskInDatabase(
      database,
      liveContext,
      taskId,
      (scoped, live, existing) =>
        this.prepareTaskFieldPatch(scoped, live, taskId, existing, patch),
      beforeWrite,
    );
  }

  async updateTask(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: UpdateTaskInput,
  ): Promise<TaskView> {
    if (input.projectId !== context.projectPublicId) {
      throw new HTTPException(403, {
        message: "Tasker session does not match the requested Lia project.",
      });
    }
    const prepared = prepareTaskCreate(input);
    // Legacy PUT still supplies every field, clearing omitted assignee/dates.
    const patch: TaskFieldPatch = {
      title: prepared.input.title,
      description: prepared.input.description,
      status: prepared.input.status,
      priority: prepared.priority,
      position: input.position,
      userId: prepared.input.userId ?? null,
      startDate: isoDate(prepared.startDate),
      dueDate: isoDate(prepared.dueDate),
    };
    return this.mutateTask(
      context,
      taskId,
      (database, liveContext, existingTask) =>
        this.prepareTaskFieldPatch(
          database,
          liveContext,
          taskId,
          existingTask,
          patch,
        ),
    );
  }

  async deleteTask(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<TaskView> {
    const startedAt = Date.now();
    const result = await withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const existingTask = await this.getTaskFromDatabase(
          database,
          liveContext,
          taskId,
          true,
        );
        const [deleted] = await database
          .delete(taskTable)
          .where(
            and(
              eq(taskTable.id, taskId),
              eq(taskTable.projectId, liveContext.projectInternalId),
            ),
          )
          .returning({ id: taskTable.id });
        if (!deleted) {
          throw new HTTPException(404, { message: "Task not found" });
        }
        return existingTask;
      },
    );
    emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
      event: "tasker.mutation.committed",
      operation: "task.delete",
      projectPublicId: context.projectPublicId,
      taskCount: 1,
      activityCount: 0,
      notificationCount: 0,
      elapsedMs: Date.now() - startedAt,
    });
    return result;
  }

  async bulkUpdateTasks(
    context: TaskerAuthorizationContext,
    input: BulkTaskInput,
  ): Promise<{ success: true; updatedCount: number }> {
    const startedAt = Date.now();
    const notificationRecipients = new Set<string>();
    let notificationCount = 0;
    const result: { success: true; updatedCount: number } =
      await withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
    const uniqueTaskIds = [...new Set(input.taskIds)];
    if (uniqueTaskIds.length === 0) {
      throw new HTTPException(400, { message: "At least one task is required" });
    }
    const tasks = await database
      .select({
        id: taskTable.id,
        title: taskTable.title,
        status: taskTable.status,
        priority: taskTable.priority,
        userId: taskTable.userId,
        dueDate: taskTable.dueDate,
        assigneeName: liaUserTable.displayName,
      })
      .from(taskTable)
      .leftJoin(liaUserTable, eq(taskTable.userId, liaUserTable.id))
      .where(
        and(
          eq(taskTable.projectId, liveContext.projectInternalId),
          inArray(taskTable.id, uniqueTaskIds),
        ),
      )
      .for("update", { of: lockTarget(taskTable) });
    if (tasks.length !== uniqueTaskIds.length) {
      throw new HTTPException(404, {
        message: "One or more tasks were not found in this Lia project",
      });
    }

    const scopedTasks = and(
      eq(taskTable.projectId, liveContext.projectInternalId),
      inArray(taskTable.id, uniqueTaskIds),
    );

    switch (input.operation) {
      case "updateStatus": {
        if (!input.value) {
          throw new HTTPException(400, { message: "Status value is required" });
        }
        const [column] = await database
          .select({ id: columnTable.id })
          .from(columnTable)
          .where(
            and(
              eq(columnTable.projectId, liveContext.projectInternalId),
              eq(columnTable.slug, input.value),
            ),
          )
          .limit(1)
          .for("share");
        if (!column && input.value !== "planned" && input.value !== "archived") {
          throw new HTTPException(400, {
            message: `Invalid task status: ${input.value}`,
          });
        }
        const changedTasks = tasks.filter((task) => task.status !== input.value);
        if (changedTasks.length === 0) {
          return { success: true, updatedCount: 0 };
        }
        await database
          .update(taskTable)
          .set({ status: input.value, columnId: column?.id ?? null })
          .where(
            and(
              eq(taskTable.projectId, liveContext.projectInternalId),
              inArray(
                taskTable.id,
                changedTasks.map(({ id }) => id),
              ),
            ),
          );
        for (const task of changedTasks) {
          await database.insert(activityTable).values({
            taskId: task.id,
            type: "status_changed",
            userId: liveContext.userId,
            eventData: {
              oldStatus: task.status,
              newStatus: input.value,
            },
          });
          await createEligibleTaskNotifications(database, liveContext, {
            recipientIds: task.userId ? [task.userId] : [],
            taskId: task.id,
            type: "task_status_changed",
            eventData: {
              taskTitle: task.title,
              oldStatus: task.status,
              newStatus: input.value,
              projectId: liveContext.projectPublicId,
              workspaceId: liveContext.organizationPublicId,
            },
            onCreated: (ids) => {
              notificationCount += ids.length;
              for (const id of ids) notificationRecipients.add(id);
            },
          });
        }
        return { success: true, updatedCount: changedTasks.length };
      }

      case "updatePriority": {
        if (!input.value) {
          throw new HTTPException(400, {
            message: "Priority value is required",
          });
        }
        const priority = assertTaskPriority(input.value);
        const changedTasks = tasks.filter((task) => task.priority !== priority);
        if (changedTasks.length === 0) {
          return { success: true, updatedCount: 0 };
        }
        await database
          .update(taskTable)
          .set({ priority })
          .where(
            and(
              eq(taskTable.projectId, liveContext.projectInternalId),
              inArray(
                taskTable.id,
                changedTasks.map(({ id }) => id),
              ),
            ),
          );
        for (const task of changedTasks) {
          await database.insert(activityTable).values({
            taskId: task.id,
            type: "priority_changed",
            userId: liveContext.userId,
            eventData: {
              oldPriority: task.priority,
              newPriority: priority,
            },
          });
        }
        return { success: true, updatedCount: changedTasks.length };
      }

      case "updateAssignee": {
        const assignee = await this.resolveAssignee(
          liveContext,
          input.value,
          database,
        );
        const changedTasks = tasks.filter((task) => task.userId !== assignee.id);
        if (changedTasks.length === 0) {
          return { success: true, updatedCount: 0 };
        }
        await database
          .update(taskTable)
          .set({ userId: assignee.id })
          .where(
            and(
              eq(taskTable.projectId, liveContext.projectInternalId),
              inArray(
                taskTable.id,
                changedTasks.map(({ id }) => id),
              ),
            ),
          );
        for (const task of changedTasks) {
          await database.insert(activityTable).values({
            taskId: task.id,
            type: assignee.id ? "assignee_changed" : "unassigned",
            userId: liveContext.userId,
            eventData: assigneeActivityData(
              { id: task.userId, name: task.assigneeName },
              assignee,
              liveContext.userId,
            ),
          });
          await createEligibleTaskNotifications(database, liveContext, {
            recipientIds: assignee.id ? [assignee.id] : [],
            taskId: task.id,
            type: "task_assignee_changed",
            eventData: {
              taskTitle: task.title,
              projectId: liveContext.projectPublicId,
              workspaceId: liveContext.organizationPublicId,
            },
            onCreated: (ids) => {
              notificationCount += ids.length;
              for (const id of ids) notificationRecipients.add(id);
            },
          });
        }
        return { success: true, updatedCount: changedTasks.length };
      }

      case "updateDueDate": {
        const dueDate = input.value ? new Date(input.value) : null;
        if (dueDate && Number.isNaN(dueDate.getTime())) {
          throw new HTTPException(400, {
            message: `Invalid date value "${input.value}"`,
          });
        }
        const normalizedDueDate = isoDate(dueDate);
        const changedTasks = tasks.filter(
          (task) => isoDate(task.dueDate) !== normalizedDueDate,
        );
        if (changedTasks.length === 0) {
          return { success: true, updatedCount: 0 };
        }
        await database
          .update(taskTable)
          .set({ dueDate })
          .where(
            and(
              eq(taskTable.projectId, liveContext.projectInternalId),
              inArray(
                taskTable.id,
                changedTasks.map(({ id }) => id),
              ),
            ),
          );
        for (const task of changedTasks) {
          await database.insert(activityTable).values({
            taskId: task.id,
            type: "due_date_changed",
            userId: liveContext.userId,
            eventData: {
              oldDueDate: isoDate(task.dueDate),
              newDueDate: normalizedDueDate,
            },
          });
        }
        return { success: true, updatedCount: changedTasks.length };
      }

      case "delete": {
        await database.delete(taskTable).where(scopedTasks);
        return { success: true, updatedCount: tasks.length };
      }

      case "addLabel": {
        if (!input.value) {
          throw new HTTPException(400, { message: "Label ID is required" });
        }
        const [paletteLabel] = await database
          .select({
            id: labelTable.id,
            name: labelTable.name,
            color: labelTable.color,
          })
          .from(labelTable)
          .where(
            and(
              eq(labelTable.id, input.value),
              eq(labelTable.projectId, liveContext.projectInternalId),
              isNull(labelTable.taskId),
            ),
          )
          .limit(1)
          .for("share", { of: lockTarget(labelTable) });
        if (!paletteLabel) {
          throw new HTTPException(404, { message: "Label not found" });
        }

        let updatedCount = 0;
        for (const task of tasks) {
          const [existingAssignment] = await database
            .select({ id: labelTable.id })
            .from(labelTable)
            .where(
              and(
                eq(labelTable.projectId, liveContext.projectInternalId),
                eq(labelTable.taskId, task.id),
                eq(labelTable.name, paletteLabel.name),
              ),
            )
            .limit(1);
          if (existingAssignment) continue;

          const insertedAssignments = await database
            .insert(labelTable)
            .values({
              projectId: liveContext.projectInternalId,
              taskId: task.id,
              name: paletteLabel.name,
              color: paletteLabel.color,
            })
            .onConflictDoNothing({
              target: [labelTable.taskId, labelTable.name],
            })
            .returning({ taskId: labelTable.taskId });
          if (insertedAssignments.length === 0) continue;
          updatedCount += 1;
          await database.insert(activityTable).values({
            taskId: task.id,
            type: "label_assigned",
            userId: liveContext.userId,
            eventData: { labelId: paletteLabel.id, labelName: paletteLabel.name },
          });
        }
        return { success: true, updatedCount };
      }

      case "removeLabel": {
        if (!input.value) {
          throw new HTTPException(400, { message: "Label ID is required" });
        }
        const [paletteLabel] = await database
          .select({ id: labelTable.id, name: labelTable.name })
          .from(labelTable)
          .where(
            and(
              eq(labelTable.id, input.value),
              eq(labelTable.projectId, liveContext.projectInternalId),
              isNull(labelTable.taskId),
            ),
          )
          .limit(1)
          .for("share", { of: lockTarget(labelTable) });
        if (!paletteLabel) {
          throw new HTTPException(404, { message: "Label not found" });
        }

        const deletedAssignments = await database
          .delete(labelTable)
          .where(
            and(
              eq(labelTable.projectId, liveContext.projectInternalId),
              inArray(labelTable.taskId, uniqueTaskIds),
              eq(labelTable.name, paletteLabel.name),
            ),
          )
          .returning({ taskId: labelTable.taskId });
        const deletedTaskIds = deletedAssignments.flatMap(({ taskId }) =>
          taskId ? [taskId] : [],
        );
        for (const taskId of deletedTaskIds) {
          await database.insert(activityTable).values({
            taskId,
            type: "label_unassigned",
            userId: liveContext.userId,
            eventData: {
              labelId: paletteLabel.id,
              labelName: paletteLabel.name,
            },
          });
        }
        return { success: true, updatedCount: deletedTaskIds.length };
      }
    }
      },
    );
    this.emitNotificationInvalidation(
      context,
      notificationRecipients,
    );
    if (result.updatedCount > 0) {
      emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
        event: "tasker.mutation.committed",
        operation: `task.bulk.${input.operation}`,
        projectPublicId: context.projectPublicId,
        taskCount: result.updatedCount,
        activityCount: input.operation === "delete" ? 0 : result.updatedCount,
        notificationCount,
        elapsedMs: Date.now() - startedAt,
      });
    }
    return result;
  }

  async getTask(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<TaskView> {
    return withProjectTransaction(
      this.database,
      context,
      "read",
      (database, liveContext) =>
        this.getTaskFromDatabase(
          database,
          liveContext,
          taskId,
          false,
          true,
        ),
    );
  }

  async moveTask(
    context: TaskerAuthorizationContext,
    taskId: string,
    input: MoveTaskInput,
  ): Promise<MoveTaskResponse> {
    const execution = await this.moveExecutor.execute(context, taskId, input);
    this.emitNotificationInvalidation(
      context,
      new Set(execution.sourceNotificationRecipients),
    );
    this.emitNotificationInvalidation(
      execution.destinationContext,
      new Set(execution.destinationNotificationRecipients),
    );
    return {
      task: execution.task,
      movedTaskIds: execution.movedTaskIds,
      sourceProjectId: context.projectPublicId,
      destinationProjectId: execution.destinationContext.projectPublicId,
    };
  }
}
