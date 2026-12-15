import { randomUUID } from "node:crypto";

import {
  and,
  asc,
  eq,
  inArray,
  isNull,
  or,
  sql,
} from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { resolveTaskerProjectAccess } from "../current-project-membership.js";
import { postgresErrorCode } from "../database/postgres-error.js";
import { lockTarget } from "../database/lock-target.js";
import type { TaskerDatabase } from "../database/session-store.js";
import { resolveLockedRecipients } from "../database/authority.js";
import {
  activityTable,
  columnTable,
  commentTable,
  externalLinkTable,
  labelTable,
  liaProjectTable,
  notificationTable,
  taskMoveManifestTable,
  taskRelationTable,
  taskTable,
} from "../database/schema.js";
import { acquireProjectTransactionLocks } from "../project-transaction-lock.js";
import {
  emitTaskerStructuredLog,
  emitTaskerStructuredLogBestEffort,
  type TaskerStructuredLogWriter,
} from "../observability.js";
import { acquireTaskNumberAllocationLock } from "../task-numbering-lock.js";
import {
  activityRenderableValues,
  valueContainsLiaProjectAssetReference,
} from "./asset-reference.js";
import type { TaskView } from "./routes.js";

export type MoveTaskInput = {
  destinationProjectId: string;
  destinationStatus?: string;
};

export type MoveTaskExecution = {
  task: TaskView;
  destinationContext: TaskerAuthorizationContext;
  destinationNotificationRecipients: string[];
  detachedSourceNotificationRecipients: string[];
  manifestId: string;
  movedTaskIds: string[];
  sourceNotificationRecipients: string[];
};

export type MoveTaskState = {
  taskId: string;
  projectId: string;
  number: number | null;
  status: string;
  columnId: string | null;
  position: number | null;
  assigneeId: string | null;
};

export type RelationState = {
  id: string;
  sourceTaskId: string;
  targetTaskId: string;
  relationType: string;
};

export type LabelAssignmentState = {
  id: string;
  taskId: string;
  projectId: string;
  name: string;
  color: string;
};

export type NotificationLinkState = {
  id: string;
  projectId: string;
  taskId: string | null;
};

export type DestinationLabelState = {
  id: string;
  projectId: string;
  name: string;
  color: string;
};

export type CarriedRowIds = {
  activityIds: string[];
  commentIds: string[];
  externalLinkIds: string[];
  labelAssignmentIds: string[];
  notificationIds: string[];
};

export type MoveManifestState = {
  closureTaskIds: string[];
  tasks: MoveTaskState[];
  relations: RelationState[];
  labelAssignments: LabelAssignmentState[];
  notifications: NotificationLinkState[];
  carriedRowIds: CarriedRowIds;
  createdDestinationLabelIds: string[];
  createdDestinationLabels: DestinationLabelState[];
  emittedActivityIds: string[];
  createdNotificationIds: string[];
};

export class TaskMoveContractError extends HTTPException {
  readonly code: string;

  constructor(
    status: 400 | 403 | 409 | 503,
    code: string,
    message: string,
  ) {
    super(status, {
      message,
      res: Response.json({ error: message, code }, { status }),
    });
    this.code = code;
  }
}

const conflict = (code: string, message: string): never => {
  throw new TaskMoveContractError(409, code, message);
};

const destinationAccessDenied = (): TaskMoveContractError =>
  new TaskMoveContractError(
    403,
    "TASK_MOVE_DESTINATION_ACCESS_DENIED",
    "Destination project is unavailable.",
  );

const sortedUnique = (values: readonly string[]): string[] =>
  [...new Set(values)].sort();

const relationState = (relations: readonly RelationState[]): RelationState[] =>
  [...relations].sort((left, right) => left.id.localeCompare(right.id));

const subtaskChildrenBySource = (
  relations: readonly RelationState[],
): ReadonlyMap<string, readonly string[]> => {
  const children = new Map<string, string[]>();
  for (const relation of relations) {
    if (relation.relationType !== "subtask") continue;
    const bucket = children.get(relation.sourceTaskId) ?? [];
    bucket.push(relation.targetTaskId);
    children.set(relation.sourceTaskId, bucket);
  }
  for (const bucket of children.values()) bucket.sort();
  return children;
};

const hasDirectedCycle = (
  closure: ReadonlySet<string>,
  children: ReadonlyMap<string, readonly string[]>,
): boolean => {
  const indegree = new Map<string, number>();
  for (const taskId of closure) indegree.set(taskId, 0);
  for (const sourceTaskId of closure) {
    for (const targetTaskId of children.get(sourceTaskId) ?? []) {
      if (!closure.has(targetTaskId)) continue;
      indegree.set(targetTaskId, (indegree.get(targetTaskId) ?? 0) + 1);
    }
  }

  const queue: string[] = [];
  for (const [taskId, degree] of indegree) {
    if (degree === 0) queue.push(taskId);
  }

  let visitedCount = 0;
  let queueIndex = 0;
  while (queueIndex < queue.length) {
    const taskId = queue[queueIndex++];
    if (!taskId) continue;
    visitedCount += 1;
    for (const targetTaskId of children.get(taskId) ?? []) {
      if (!closure.has(targetTaskId)) continue;
      const nextDegree = (indegree.get(targetTaskId) ?? 0) - 1;
      indegree.set(targetTaskId, nextDegree);
      if (nextDegree === 0) queue.push(targetTaskId);
    }
  }

  return visitedCount !== closure.size;
};

export const deriveSafeMoveClosure = (input: {
  rootTaskId: string;
  sourceTaskIds: ReadonlySet<string>;
  relations: readonly RelationState[];
}): string[] => {
  const closureOrder: string[] = [];
  const closure = new Set<string>();
  const children = subtaskChildrenBySource(input.relations);
  const queue = [input.rootTaskId];
  let queueIndex = 0;
  while (queueIndex < queue.length) {
    const taskId = queue[queueIndex++];
    if (!taskId || closure.has(taskId)) continue;
    if (!input.sourceTaskIds.has(taskId)) {
      conflict(
        "TASK_MOVE_RELATION_SCOPE_CONFLICT",
        "The task hierarchy crosses the source project boundary.",
      );
    }
    closure.add(taskId);
    closureOrder.push(taskId);
    queue.push(...(children.get(taskId) ?? []));
  }

  if (hasDirectedCycle(closure, children)) {
    conflict(
      "TASK_MOVE_HIERARCHY_CYCLE",
      "The task hierarchy contains a cycle and cannot be moved safely.",
    );
  }
  for (const relation of input.relations) {
    const sourceInside = closure.has(relation.sourceTaskId);
    const targetInside = closure.has(relation.targetTaskId);
    if (sourceInside === targetInside) continue;
    if (relation.relationType === "subtask" && targetInside) {
      conflict(
        "TASK_MOVE_EXTERNAL_PARENT_CONFLICT",
        "A task in the subtree has a parent outside the moved subtree.",
      );
    }
    conflict(
      "TASK_MOVE_RELATION_SCOPE_CONFLICT",
      "A relation connects the moved subtree to a task outside it.",
    );
  }
  return closureOrder;
};

const selectedMoveTaskFields = {
  id: taskTable.id,
  projectId: taskTable.projectId,
  position: taskTable.position,
  number: taskTable.number,
  userId: taskTable.userId,
  title: taskTable.title,
  description: taskTable.description,
  status: taskTable.status,
  columnId: taskTable.columnId,
};

type SelectedMoveTask = {
  id: string;
  projectId: string;
  position: number | null;
  number: number | null;
  userId: string | null;
  title: string;
  description: string | null;
  status: string;
  columnId: string | null;
};

const moveTaskState = (
  task: SelectedMoveTask,
  patch: Partial<MoveTaskState> = {},
): MoveTaskState => ({
  taskId: task.id,
  projectId: task.projectId,
  number: task.number,
  status: task.status,
  columnId: task.columnId,
  position: task.position,
  assigneeId: task.userId,
  ...patch,
});

export class DrizzleTaskMoveExecutor {
  constructor(
    private readonly database: TaskerDatabase,
    private readonly enabled: boolean,
    private readonly readMovedTask?: (
      database: TaskerDatabase,
      context: TaskerAuthorizationContext,
      taskId: string,
    ) => Promise<TaskView>,
    private readonly emitStructuredLog: TaskerStructuredLogWriter =
      emitTaskerStructuredLog,
  ) {}

  async execute(
    context: TaskerAuthorizationContext,
    rootTaskId: string,
    input: MoveTaskInput,
  ): Promise<MoveTaskExecution> {
    if (!this.enabled) {
      throw new TaskMoveContractError(
        503,
        "TASK_MOVE_DISABLED",
        "Cross-project task move is not enabled in this lane.",
      );
    }
    const destinationProjectPublicId = input.destinationProjectId.trim();
    if (!destinationProjectPublicId) {
      throw new TaskMoveContractError(
        400,
        "TASK_MOVE_DESTINATION_REQUIRED",
        "A destination project is required.",
      );
    }
    if (destinationProjectPublicId === context.projectPublicId) {
      throw new TaskMoveContractError(
        400,
        "TASK_MOVE_SAME_PROJECT",
        "Task is already in that project.",
      );
    }

    const [destinationIdentity] = await this.database
      .select({
        id: liaProjectTable.id,
        publicId: liaProjectTable.projectPublicId,
      })
      .from(liaProjectTable)
      .where(
        and(
          eq(liaProjectTable.organizationId, context.organizationInternalId),
          eq(liaProjectTable.projectPublicId, destinationProjectPublicId),
        ),
      )
      .limit(1);
    if (!destinationIdentity) {
      throw destinationAccessDenied();
    }

    const startedAt = Date.now();
    let lastSerializationFailure: unknown;
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      try {
        const execution = await this.database.transaction(
          async (transaction) => {
            const database = transaction as unknown as TaskerDatabase;
            await acquireProjectTransactionLocks(
              database,
              [context.projectInternalId, destinationIdentity.id],
              "exclusive",
            );
            const sourceContext = await resolveTaskerProjectAccess(
              database,
              context,
              { access: "write", lockAuthorityRows: true },
            );
            let destinationContext: TaskerAuthorizationContext;
            try {
              destinationContext = await resolveTaskerProjectAccess(
                database,
                context,
                {
                  access: "write",
                  projectPublicId: destinationIdentity.publicId,
                  projectInternalId: destinationIdentity.id,
                  lockAuthorityRows: true,
                },
              );
            } catch (error) {
              if (
                error instanceof HTTPException &&
                (error.status === 403 || error.status === 404)
              ) {
                throw destinationAccessDenied();
              }
              throw error;
            }

            const projects = await database
              .select({
                id: liaProjectTable.id,
                publicId: liaProjectTable.projectPublicId,
                name: liaProjectTable.name,
              })
              .from(liaProjectTable)
              .where(
                inArray(liaProjectTable.id, [
                  sourceContext.projectInternalId,
                  destinationContext.projectInternalId,
                ]),
              );
            // Both project-access helpers above already hold these rows
            // FOR SHARE until this transaction commits.

            const sourceProject = projects.find(
              (project) => project.id === sourceContext.projectInternalId,
            );
            const destinationProject = projects.find(
              (project) => project.id === destinationContext.projectInternalId,
            );
            if (!sourceProject || !destinationProject) {
              throw new HTTPException(404, { message: "Project not found" });
            }

            const sourceTasks = (await database
              .select(selectedMoveTaskFields)
              .from(taskTable)
              .where(eq(taskTable.projectId, sourceContext.projectInternalId))
              .orderBy(asc(taskTable.id))
              .for("update", { of: lockTarget(taskTable) })) as SelectedMoveTask[];
            if (!sourceTasks.some((task) => task.id === rootTaskId)) {
              throw new HTTPException(404, { message: "Task not found" });
            }
            const sourceTaskIds = sourceTasks.map((task) => task.id);
            const relations = (await database
              .select({
                id: taskRelationTable.id,
                sourceTaskId: taskRelationTable.sourceTaskId,
                targetTaskId: taskRelationTable.targetTaskId,
                relationType: taskRelationTable.relationType,
              })
              .from(taskRelationTable)
              .where(
                or(
                  inArray(taskRelationTable.sourceTaskId, sourceTaskIds),
                  inArray(taskRelationTable.targetTaskId, sourceTaskIds),
                ),
              )
              .orderBy(asc(taskRelationTable.createdAt), asc(taskRelationTable.id))
              .for("update", { of: lockTarget(taskRelationTable) })) as RelationState[];
            const closureTaskIds = deriveSafeMoveClosure({
              rootTaskId,
              sourceTaskIds: new Set(sourceTaskIds),
              relations,
            });
            const closureSet = new Set(closureTaskIds);
            const closureTasks: SelectedMoveTask[] = closureTaskIds.map((taskId) => {
              const task = sourceTasks.find((candidate) => candidate.id === taskId);
              if (!task) {
                conflict(
                  "TASK_MOVE_HIERARCHY_DRIFT",
                  "The task hierarchy changed while the move was being prepared.",
                );
              }
              return task as SelectedMoveTask;
            });
            const touchingRelations = relations.filter(
              (relation) =>
                closureSet.has(relation.sourceTaskId) ||
                closureSet.has(relation.targetTaskId),
            );

            const [activities, comments, externalLinks, assignments, notifications] =
              await Promise.all([
                database
                  .select({
                    id: activityTable.id,
                    content: activityTable.content,
                    eventData: activityTable.eventData,
                    externalUrl: activityTable.externalUrl,
                    externalUserAvatar: activityTable.externalUserAvatar,
                  })
                  .from(activityTable)
                  .where(inArray(activityTable.taskId, closureTaskIds))
                  .for("update", { of: lockTarget(activityTable) }),
                database
                  .select({ id: commentTable.id, content: commentTable.content })
                  .from(commentTable)
                  .where(inArray(commentTable.taskId, closureTaskIds))
                  .for("update", { of: lockTarget(commentTable) }),
                database
                  .select({
                    id: externalLinkTable.id,
                    title: externalLinkTable.title,
                    url: externalLinkTable.url,
                  })
                  .from(externalLinkTable)
                  .where(inArray(externalLinkTable.taskId, closureTaskIds))
                  .for("update", { of: lockTarget(externalLinkTable) }),
                database
                  .select({
                    id: labelTable.id,
                    taskId: labelTable.taskId,
                    projectId: labelTable.projectId,
                    name: labelTable.name,
                    color: labelTable.color,
                  })
                  .from(labelTable)
                  .where(
                    and(
                      eq(labelTable.projectId, sourceContext.projectInternalId),
                      inArray(labelTable.taskId, closureTaskIds),
                    ),
                  )
                  .orderBy(asc(labelTable.id))
                  .for("update", { of: lockTarget(labelTable) }),
                database
                  .select({
                    id: notificationTable.id,
                    projectId: notificationTable.projectId,
                    taskId: notificationTable.taskId,
                    userId: notificationTable.userId,
                    title: notificationTable.title,
                    content: notificationTable.content,
                    eventData: notificationTable.eventData,
                  })
                  .from(notificationTable)
                  .where(inArray(notificationTable.taskId, closureTaskIds))
                  .for("update", { of: lockTarget(notificationTable) }),
              ]);

            const renderableValues: unknown[] = [
              ...closureTasks.map((task) => task.description),
              ...activities.flatMap(activityRenderableValues),
              ...comments.map((comment) => comment.content),
              ...externalLinks.flatMap((link) => [link.title, link.url]),
              ...notifications.flatMap((notification) => [
                notification.title,
                notification.content,
                notification.eventData,
              ]),
            ];
            if (
              renderableValues.some((value) =>
                valueContainsLiaProjectAssetReference(
                  value,
                  sourceContext.organizationPublicId,
                  sourceContext.projectPublicId,
                ),
              )
            ) {
              conflict(
                "TASK_MOVE_ASSET_SCOPE_CONFLICT",
                "The moved subtree contains a Lia Asset URL owned by the source project.",
              );
            }

            const destinationColumns = await database
              .select({
                id: columnTable.id,
                slug: columnTable.slug,
                position: columnTable.position,
              })
              .from(columnTable)
              .where(eq(columnTable.projectId, destinationContext.projectInternalId))
              .orderBy(asc(columnTable.position), asc(columnTable.id))
              .for("share");
            if (destinationColumns.length === 0) {
              throw new TaskMoveContractError(
                400,
                "TASK_MOVE_DESTINATION_WORKFLOW_MISSING",
                "Destination project does not have a workflow.",
              );
            }
            const requestedRootColumn = input.destinationStatus
              ? destinationColumns.find(
                  (column) => column.slug === input.destinationStatus,
                )
              : undefined;
            if (input.destinationStatus && !requestedRootColumn) {
              throw new TaskMoveContractError(
                400,
                "TASK_MOVE_DESTINATION_STATUS_INVALID",
                "Selected status is not valid for the destination project.",
              );
            }

            const relevantRecipientIds = sortedUnique([
              ...closureTasks.flatMap((task) => (task.userId ? [task.userId] : [])),
              ...notifications.map((notification) => notification.userId),
            ]);
            const activeDestinationMemberships =
              relevantRecipientIds.length === 0
                ? []
                : await resolveLockedRecipients(
                    database, destinationContext, relevantRecipientIds,
                  );
            const destinationMemberIds = new Set(
              activeDestinationMemberships.map(({ userId }) => userId),
            );
            const inaccessibleAssignee = closureTasks.find(
              (task) => task.userId && !destinationMemberIds.has(task.userId),
            );
            if (inaccessibleAssignee) {
              conflict(
                "TASK_MOVE_ASSIGNEE_SCOPE_CONFLICT",
                "An assignee in the moved subtree is not an active member of the destination project.",
              );
            }

            await acquireTaskNumberAllocationLock(
              database,
              destinationContext.projectInternalId,
            );
            const destinationTasks = (await database
              .select(selectedMoveTaskFields)
              .from(taskTable)
              .where(eq(taskTable.projectId, destinationContext.projectInternalId))
              .orderBy(asc(taskTable.id))
              .for("update", { of: lockTarget(taskTable) })) as SelectedMoveTask[];
            let nextNumber = destinationTasks.reduce(
              (maximum, task) => Math.max(maximum, task.number ?? 0),
              0,
            );
            const nextPositionByStatus = new Map<string, number>();
            for (const column of destinationColumns) {
              nextPositionByStatus.set(
                column.slug,
                destinationTasks
                  .filter((task) => task.status === column.slug)
                  .reduce(
                    (maximum, task) => Math.max(maximum, task.position ?? -1),
                    -1,
                  ) + 1,
              );
            }
            const rootTask = closureTasks[0];
            if (!rootTask) {
              throw new HTTPException(404, { message: "Task not found" });
            }
            const afterTasks = closureTasks.map((task) => {
              const column =
                task.id === rootTask.id
                  ? requestedRootColumn ??
                    destinationColumns.find(
                      (candidate) => candidate.slug === task.status,
                    ) ??
                    destinationColumns[0]
                  : destinationColumns.find(
                      (candidate) => candidate.slug === task.status,
                    ) ?? destinationColumns[0];
              if (!column) {
                throw new TaskMoveContractError(
                  400,
                  "TASK_MOVE_DESTINATION_WORKFLOW_MISSING",
                  "Destination project does not have a workflow.",
                );
              }
              nextNumber += 1;
              const position = nextPositionByStatus.get(column.slug) ?? 0;
              nextPositionByStatus.set(column.slug, position + 1);
              return moveTaskState(task, {
                projectId: destinationContext.projectInternalId,
                number: nextNumber,
                status: column.slug,
                columnId: column.id,
                position,
              });
            });

            const destinationPalettes = await database
              .select({
                id: labelTable.id,
                name: labelTable.name,
                color: labelTable.color,
              })
              .from(labelTable)
              .where(
                and(
                  eq(labelTable.projectId, destinationContext.projectInternalId),
                  isNull(labelTable.taskId),
                ),
              )
              .for("update", { of: lockTarget(labelTable) });
            const paletteByName = new Map(
              destinationPalettes.map((palette) => [palette.name, palette]),
            );
            const createdPalettes: Array<{
              id: string;
              name: string;
              color: string;
            }> = [];
            for (const assignment of assignments) {
              if (paletteByName.has(assignment.name)) continue;
              const palette = {
                id: randomUUID(),
                name: assignment.name,
                color: assignment.color,
              };
              paletteByName.set(palette.name, palette);
              createdPalettes.push(palette);
            }
            const afterAssignments: LabelAssignmentState[] = assignments.map(
              (assignment) => ({
                id: assignment.id,
                taskId: assignment.taskId as string,
                projectId: destinationContext.projectInternalId,
                name: assignment.name,
                color:
                  paletteByName.get(assignment.name)?.color ?? assignment.color,
              }),
            );

            const afterExistingNotifications: NotificationLinkState[] =
              notifications.map((notification) =>
                destinationMemberIds.has(notification.userId)
                  ? {
                      id: notification.id,
                      projectId: destinationContext.projectInternalId,
                      taskId: notification.taskId,
                    }
                  : {
                      id: notification.id,
                      projectId: sourceContext.projectInternalId,
                      taskId: null,
                    },
              );
            const moveActivityIds = closureTasks.map(() => randomUUID());
            const newMoveNotifications = closureTasks.flatMap((task, index) => {
              if (
                !task.userId ||
                task.userId === sourceContext.userId ||
                !destinationMemberIds.has(task.userId)
              ) {
                return [];
              }
              return [
                {
                  id: randomUUID(),
                  projectId: destinationContext.projectInternalId,
                  userId: task.userId,
                  taskId: task.id,
                  type: "task_moved",
                  title: "Task moved",
                  content: null,
                  eventData: {
                    taskTitle: task.title,
                    fromProjectId: sourceContext.projectPublicId,
                    toProjectId: destinationContext.projectPublicId,
                    oldStatus: task.status,
                    newStatus: afterTasks[index]?.status,
                    oldTaskNumber: task.number,
                    newTaskNumber: afterTasks[index]?.number,
                  },
                },
              ];
            });
            const beforeState: MoveManifestState = {
              closureTaskIds: sortedUnique(closureTaskIds),
              tasks: closureTasks
                .map((task) => moveTaskState(task))
                .sort((left, right) => left.taskId.localeCompare(right.taskId)),
              relations: relationState(touchingRelations),
              labelAssignments: assignments
                .map((assignment) => ({
                  id: assignment.id,
                  taskId: assignment.taskId as string,
                  projectId: assignment.projectId,
                  name: assignment.name,
                  color: assignment.color,
                }))
                .sort((left, right) => left.id.localeCompare(right.id)),
              notifications: notifications
                .map((notification) => ({
                  id: notification.id,
                  projectId: notification.projectId,
                  taskId: notification.taskId,
                }))
                .sort((left, right) => left.id.localeCompare(right.id)),
              carriedRowIds: {
                activityIds: sortedUnique(activities.map(({ id }) => id)),
                commentIds: sortedUnique(comments.map(({ id }) => id)),
                externalLinkIds: sortedUnique(externalLinks.map(({ id }) => id)),
                labelAssignmentIds: sortedUnique(
                  assignments.map(({ id }) => id),
                ),
                notificationIds: sortedUnique(
                  notifications.map(({ id }) => id),
                ),
              },
              createdDestinationLabelIds: [],
              createdDestinationLabels: [],
              emittedActivityIds: [],
              createdNotificationIds: [],
            };
            const afterState: MoveManifestState = {
              closureTaskIds: sortedUnique(closureTaskIds),
              tasks: afterTasks
                .slice()
                .sort((left, right) => left.taskId.localeCompare(right.taskId)),
              relations: relationState(touchingRelations),
              labelAssignments: afterAssignments
                .slice()
                .sort((left, right) => left.id.localeCompare(right.id)),
              notifications: [
                ...afterExistingNotifications,
                ...newMoveNotifications.map((notification) => ({
                  id: notification.id,
                  projectId: notification.projectId,
                  taskId: notification.taskId,
                })),
              ].sort((left, right) => left.id.localeCompare(right.id)),
              carriedRowIds: {
                activityIds: sortedUnique([
                  ...activities.map(({ id }) => id),
                  ...moveActivityIds,
                ]),
                commentIds: sortedUnique(comments.map(({ id }) => id)),
                externalLinkIds: sortedUnique(externalLinks.map(({ id }) => id)),
                labelAssignmentIds: sortedUnique(
                  assignments.map(({ id }) => id),
                ),
                notificationIds: sortedUnique([
                  ...notifications.map(({ id }) => id),
                  ...newMoveNotifications.map(({ id }) => id),
                ]),
              },
              createdDestinationLabelIds: sortedUnique(
                createdPalettes.map(({ id }) => id),
              ),
              createdDestinationLabels: createdPalettes
                .map((palette) => ({
                  ...palette,
                  projectId: destinationContext.projectInternalId,
                }))
                .sort((left, right) => left.id.localeCompare(right.id)),
              emittedActivityIds: sortedUnique(moveActivityIds),
              createdNotificationIds: sortedUnique(
                newMoveNotifications.map(({ id }) => id),
              ),
            };
            const manifestId = randomUUID();
            await database.insert(taskMoveManifestTable).values({
              id: manifestId,
              rootTaskId,
              sourceProjectId: sourceContext.projectInternalId,
              destinationProjectId: destinationContext.projectInternalId,
              actorUserId: sourceContext.userId,
              beforeState,
              afterState,
              status: "committed",
              // `defaultNow()` uses PostgreSQL transaction-start time. A Move
              // can start first, wait on the project locks, and commit second;
              // stamp at the serialized manifest write so recovery's strict
              // LIFO order follows the order those locks were actually won.
              createdAt: sql<Date>`clock_timestamp()`,
            });

            if (createdPalettes.length > 0) {
              await database.insert(labelTable).values(
                createdPalettes.map((palette) => ({
                  ...palette,
                  projectId: destinationContext.projectInternalId,
                  taskId: null,
                })),
              );
            }

            // Revalidate both authority scopes immediately before changing any
            // project-owned row. The held exclusive project locks prevent every
            // conforming writer from inserting unseen closure data.
            await resolveTaskerProjectAccess(database, sourceContext, {
              access: "write",
              lockAuthorityRows: true,
            });
            await resolveTaskerProjectAccess(database, destinationContext, {
              access: "write",
              lockAuthorityRows: true,
            });

            for (const state of afterTasks) {
              const [updated] = await database
                .update(taskTable)
                .set({
                  projectId: state.projectId,
                  number: state.number,
                  status: state.status,
                  columnId: state.columnId,
                  position: state.position,
                })
                .where(
                  and(
                    eq(taskTable.id, state.taskId),
                    eq(taskTable.projectId, sourceContext.projectInternalId),
                  ),
                )
                .returning({ id: taskTable.id });
              if (!updated) {
                conflict(
                  "TASK_MOVE_TASK_DRIFT",
                  "A task changed while the move was committing.",
                );
              }
            }
            for (const assignment of afterAssignments) {
              const [updated] = await database
                .update(labelTable)
                .set({
                  projectId: assignment.projectId,
                  color: assignment.color,
                })
                .where(eq(labelTable.id, assignment.id))
                .returning({ id: labelTable.id });
              if (!updated) {
                conflict(
                  "TASK_MOVE_LABEL_DRIFT",
                  "A task label changed while the move was committing.",
                );
              }
            }
            for (const notification of afterExistingNotifications) {
              const [updated] = await database
                .update(notificationTable)
                .set({
                  projectId: notification.projectId,
                  taskId: notification.taskId,
                })
                .where(eq(notificationTable.id, notification.id))
                .returning({ id: notificationTable.id });
              if (!updated) {
                conflict(
                  "TASK_MOVE_NOTIFICATION_DRIFT",
                  "A task notification changed while the move was committing.",
                );
              }
            }
            await database.insert(activityTable).values(
              closureTasks.map((task, index) => ({
                id: moveActivityIds[index],
                taskId: task.id,
                type: "moved",
                userId: sourceContext.userId,
                eventData: {
                  fromProjectId: sourceContext.projectPublicId,
                  fromProjectName: sourceProject.name,
                  toProjectId: destinationContext.projectPublicId,
                  toProjectName: destinationProject.name,
                  oldStatus: task.status,
                  newStatus: afterTasks[index]?.status,
                  oldTaskNumber: task.number,
                  newTaskNumber: afterTasks[index]?.number,
                },
              })),
            );
            if (newMoveNotifications.length > 0) {
              await database.insert(notificationTable).values(newMoveNotifications);
            }
            if (!this.readMovedTask) {
              throw new Error("Move task projection reader is not configured");
            }
            const task = await this.readMovedTask(
              database,
              destinationContext,
              rootTaskId,
            );

            return {
              task,
              destinationContext,
              destinationNotificationRecipients: sortedUnique([
                ...notifications
                  .filter((notification) =>
                    destinationMemberIds.has(notification.userId),
                  )
                  .map((notification) => notification.userId),
                ...newMoveNotifications.map((notification) => notification.userId),
              ]),
              detachedSourceNotificationRecipients: sortedUnique(
                notifications
                  .filter(
                    (notification) =>
                      !destinationMemberIds.has(notification.userId),
                  )
                  .map((notification) => notification.userId),
              ),
              manifestId,
              movedTaskIds: closureTaskIds,
              sourceNotificationRecipients: sortedUnique(
                notifications.map((notification) => notification.userId),
              ),
            } satisfies MoveTaskExecution;
          },
          { isolationLevel: "serializable" },
        );
        emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
            event: "tasker.move.completed",
            sourceProjectId: context.projectPublicId,
            destinationProjectId: destinationProjectPublicId,
            movedCount: execution.movedTaskIds.length,
            elapsedMs: Date.now() - startedAt,
        });
        return execution;
      } catch (error) {
        if (postgresErrorCode(error) === "40001") {
          lastSerializationFailure = error;
          continue;
        }
        if (error instanceof TaskMoveContractError && error.status === 409) {
          emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
              event: "tasker.move.rejected",
              reason: error.code,
              sourceProjectId: context.projectPublicId,
              destinationProjectId: destinationProjectPublicId,
          });
        }
        throw error;
      }
    }
    void lastSerializationFailure;
    emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
      event: "tasker.move.rejected",
      reason: "TASK_MOVE_SERIALIZATION_EXHAUSTED",
      sourceProjectId: context.projectPublicId,
      destinationProjectId: destinationProjectPublicId,
    });
    throw new TaskMoveContractError(
      409,
      "TASK_MOVE_SERIALIZATION_EXHAUSTED",
      "The task move conflicted with another change. Try again.",
    );
  }
}
