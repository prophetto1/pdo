import { randomUUID } from "node:crypto";

import { and, asc, desc, eq, inArray, or } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import { postgresErrorCode } from "../database/postgres-error.js";
import { lockTarget } from "../database/lock-target.js";
import type { TaskerDatabase } from "../database/session-store.js";
import {
  activityTable,
  columnTable,
  commentTable,
  externalLinkTable,
  labelTable,
  liaOrganizationTable,
  liaProjectTable,
  notificationTable,
  taskMoveManifestTable,
  taskRelationTable,
  taskTable,
} from "../database/schema.js";
import { acquireProjectTransactionLocks } from "../project-transaction-lock.js";
import {
  activityRenderableValues,
  valueContainsLiaProjectAssetReference,
} from "./asset-reference.js";
import {
  deriveSafeMoveClosure,
  TaskMoveContractError,
  type LabelAssignmentState,
  type MoveManifestState,
  type MoveTaskState,
  type NotificationLinkState,
  type RelationState,
} from "./move.js";

export type ReverseTaskMoveResult = {
  manifestId: string;
  dryRun: boolean;
  restoredTaskCount: number;
  restoredLabelCount: number;
  restoredNotificationCount: number;
  detachedCreatedNotificationCount: number;
  deletedGeneratedLabelCount: number;
  compensatingActivityCount: number;
};

const recoveryConflict = (code: string, message: string): never => {
  throw new TaskMoveContractError(409, code, message);
};

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isNullableString = (value: unknown): value is string | null =>
  typeof value === "string" || value === null;

const isNullableNumber = (value: unknown): value is number | null =>
  (typeof value === "number" && Number.isInteger(value)) || value === null;

const uniqueStrings = (values: unknown, field: string): string[] => {
  if (
    !Array.isArray(values) ||
    !values.every(
      (value) => typeof value === "string" && value.trim().length > 0,
    )
  ) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${field} is invalid.`,
    );
  }
  const result = values as string[];
  if (new Set(result).size !== result.length) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${field} contains duplicate identifiers.`,
    );
  }
  return result;
};

const requireUniqueRecordIds = (
  values: ReadonlyArray<{ id: string }>,
  field: string,
): string[] => uniqueStrings(values.map(({ id }) => id), field);

const requireExactIdSet = (
  actual: readonly string[],
  expected: readonly string[],
  field: string,
): void => {
  const left = [...actual].sort();
  const right = [...expected].sort();
  if (
    left.length !== right.length ||
    left.some((value, index) => value !== right[index])
  ) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${field} identity sets disagree.`,
    );
  }
};

export const parseMoveManifestState = (
  value: unknown,
  label: "before_state" | "after_state",
): MoveManifestState => {
  if (!isRecord(value)) {
    recoveryConflict("TASK_MOVE_MANIFEST_INVALID", `Move manifest ${label} is invalid.`);
  }
  const state = value as Record<string, unknown>;
  const closureTaskIds = uniqueStrings(state.closureTaskIds, `${label}.closureTaskIds`);
  if (closureTaskIds.length === 0) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${label} has an empty closure.`,
    );
  }
  if (!Array.isArray(state.tasks)) {
    recoveryConflict("TASK_MOVE_MANIFEST_INVALID", `Move manifest ${label}.tasks is invalid.`);
  }
  const tasks = (state.tasks as unknown[]).map((candidate): MoveTaskState => {
    if (
      !isRecord(candidate) ||
      typeof candidate.taskId !== "string" ||
      typeof candidate.projectId !== "string" ||
      !isNullableNumber(candidate.number) ||
      typeof candidate.status !== "string" ||
      !isNullableString(candidate.columnId) ||
      !isNullableNumber(candidate.position) ||
      !isNullableString(candidate.assigneeId)
    ) {
      recoveryConflict(
        "TASK_MOVE_MANIFEST_INVALID",
        `Move manifest ${label}.tasks is invalid.`,
      );
    }
    return candidate as MoveTaskState;
  });
  if (!Array.isArray(state.relations)) {
    recoveryConflict("TASK_MOVE_MANIFEST_INVALID", `Move manifest ${label}.relations is invalid.`);
  }
  const relations = (state.relations as unknown[]).map((candidate): RelationState => {
    if (
      !isRecord(candidate) ||
      typeof candidate.id !== "string" ||
      typeof candidate.sourceTaskId !== "string" ||
      typeof candidate.targetTaskId !== "string" ||
      typeof candidate.relationType !== "string"
    ) {
      recoveryConflict(
        "TASK_MOVE_MANIFEST_INVALID",
        `Move manifest ${label}.relations is invalid.`,
      );
    }
    return candidate as RelationState;
  });
  if (!Array.isArray(state.labelAssignments)) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${label}.labelAssignments is invalid.`,
    );
  }
  const labelAssignments = (state.labelAssignments as unknown[]).map(
    (candidate): LabelAssignmentState => {
      if (
        !isRecord(candidate) ||
        typeof candidate.id !== "string" ||
        typeof candidate.taskId !== "string" ||
        typeof candidate.projectId !== "string" ||
        typeof candidate.name !== "string" ||
        typeof candidate.color !== "string"
      ) {
        recoveryConflict(
          "TASK_MOVE_MANIFEST_INVALID",
          `Move manifest ${label}.labelAssignments is invalid.`,
        );
      }
      return candidate as LabelAssignmentState;
    },
  );
  if (!Array.isArray(state.notifications)) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${label}.notifications is invalid.`,
    );
  }
  const notifications = (state.notifications as unknown[]).map(
    (candidate): NotificationLinkState => {
      if (
        !isRecord(candidate) ||
        typeof candidate.id !== "string" ||
        typeof candidate.projectId !== "string" ||
        !isNullableString(candidate.taskId)
      ) {
        recoveryConflict(
          "TASK_MOVE_MANIFEST_INVALID",
          `Move manifest ${label}.notifications is invalid.`,
        );
      }
      return candidate as NotificationLinkState;
    },
  );
  if (!isRecord(state.carriedRowIds)) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${label}.carriedRowIds is invalid.`,
    );
  }
  const carried = state.carriedRowIds as Record<string, unknown>;
  const carriedRowIds = {
    activityIds: uniqueStrings(
      carried.activityIds,
      `${label}.carriedRowIds.activityIds`,
    ),
    commentIds: uniqueStrings(
      carried.commentIds,
      `${label}.carriedRowIds.commentIds`,
    ),
    externalLinkIds: uniqueStrings(
      carried.externalLinkIds,
      `${label}.carriedRowIds.externalLinkIds`,
    ),
    labelAssignmentIds: uniqueStrings(
      carried.labelAssignmentIds,
      `${label}.carriedRowIds.labelAssignmentIds`,
    ),
    notificationIds: uniqueStrings(
      carried.notificationIds,
      `${label}.carriedRowIds.notificationIds`,
    ),
  };
  const createdDestinationLabelIds = uniqueStrings(
    state.createdDestinationLabelIds,
    `${label}.createdDestinationLabelIds`,
  );
  if (!Array.isArray(state.createdDestinationLabels)) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${label}.createdDestinationLabels is invalid.`,
    );
  }
  const createdDestinationLabels = (state.createdDestinationLabels as unknown[]).map(
    (candidate) => {
      if (
        !isRecord(candidate) ||
        typeof candidate.id !== "string" ||
        typeof candidate.projectId !== "string" ||
        typeof candidate.name !== "string" ||
        typeof candidate.color !== "string"
      ) {
        recoveryConflict(
          "TASK_MOVE_MANIFEST_INVALID",
          `Move manifest ${label}.createdDestinationLabels is invalid.`,
        );
      }
      return candidate as MoveManifestState["createdDestinationLabels"][number];
    },
  );
  const emittedActivityIds = uniqueStrings(
    state.emittedActivityIds,
    `${label}.emittedActivityIds`,
  );
  const createdNotificationIds = uniqueStrings(
    state.createdNotificationIds,
    `${label}.createdNotificationIds`,
  );
  const taskIds = uniqueStrings(
    tasks.map(({ taskId }) => taskId),
    `${label}.tasks`,
  );
  requireExactIdSet(taskIds, closureTaskIds, `${label}.tasks/closureTaskIds`);
  const closure = new Set(closureTaskIds);
  if (
    tasks.some((task) => !closure.has(task.taskId)) ||
    new Set(tasks.map(({ projectId }) => projectId)).size !== 1
  ) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${label}.tasks does not describe one complete project closure.`,
    );
  }
  requireUniqueRecordIds(relations, `${label}.relations`);
  if (
    relations.some(
      (relation) =>
        !closure.has(relation.sourceTaskId) ||
        !closure.has(relation.targetTaskId),
    )
  ) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${label}.relations leaves the recorded closure.`,
    );
  }
  const labelAssignmentIds = requireUniqueRecordIds(
    labelAssignments,
    `${label}.labelAssignments`,
  );
  if (
    labelAssignments.some((assignment) => {
      const task = tasks.find(({ taskId }) => taskId === assignment.taskId);
      return !task || task.projectId !== assignment.projectId;
    })
  ) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${label}.labelAssignments leaves the recorded task scope.`,
    );
  }
  requireExactIdSet(
    labelAssignmentIds,
    carriedRowIds.labelAssignmentIds,
    `${label}.labelAssignments/carriedRowIds`,
  );
  const notificationIds = requireUniqueRecordIds(
    notifications,
    `${label}.notifications`,
  );
  if (
    notifications.some((notification) => {
      if (notification.taskId === null) return false;
      const task = tasks.find(({ taskId }) => taskId === notification.taskId);
      return !task || task.projectId !== notification.projectId;
    })
  ) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${label}.notifications leaves the recorded task scope.`,
    );
  }
  requireExactIdSet(
    notificationIds,
    carriedRowIds.notificationIds,
    `${label}.notifications/carriedRowIds`,
  );
  const createdDestinationLabelObjectIds = requireUniqueRecordIds(
    createdDestinationLabels,
    `${label}.createdDestinationLabels`,
  );
  requireExactIdSet(
    createdDestinationLabelObjectIds,
    createdDestinationLabelIds,
    `${label}.createdDestinationLabels/createdDestinationLabelIds`,
  );
  if (
    emittedActivityIds.some(
      (id) => !carriedRowIds.activityIds.includes(id),
    ) ||
    createdNotificationIds.some((id) => !notificationIds.includes(id))
  ) {
    recoveryConflict(
      "TASK_MOVE_MANIFEST_INVALID",
      `Move manifest ${label} generated-row identities are incomplete.`,
    );
  }
  return {
    closureTaskIds,
    tasks,
    relations,
    labelAssignments,
    notifications,
    carriedRowIds,
    createdDestinationLabelIds,
    createdDestinationLabels,
    emittedActivityIds,
    createdNotificationIds,
  };
};

const canonical = (value: unknown): string => {
  const normalize = (candidate: unknown): unknown => {
    if (Array.isArray(candidate)) return candidate.map(normalize);
    if (!isRecord(candidate)) return candidate;
    return Object.fromEntries(
      Object.entries(candidate)
        .sort(([left], [right]) => left.localeCompare(right))
        .map(([key, child]) => [key, normalize(child)]),
    );
  };
  return JSON.stringify(normalize(value));
};

const sorted = <T extends { id?: string; taskId?: string | null }>(values: T[]): T[] =>
  values.sort((left, right) =>
    (left.id ?? left.taskId ?? "").localeCompare(
      right.id ?? right.taskId ?? "",
    ),
  );

const exact = (current: unknown, expected: unknown, code: string, message: string) => {
  if (canonical(current) !== canonical(expected)) recoveryConflict(code, message);
};

const requireRecordedIds = (
  currentIds: readonly string[],
  requiredIds: readonly string[],
  field: string,
) => {
  const current = new Set(currentIds);
  if (requiredIds.some((id) => !current.has(id))) {
    recoveryConflict(
      "TASK_MOVE_CARRIED_ROW_MISSING",
      `A recorded ${field} row is missing; automatic reversal is unsafe.`,
    );
  }
};

export const hasExternalGeneratedLabelReference = (
  paletteId: string,
  rowsWithName: readonly { id: string }[],
  carriedAssignmentIds: ReadonlySet<string>,
): boolean =>
  rowsWithName.some(
    ({ id }) => id !== paletteId && !carriedAssignmentIds.has(id),
  );

export class DrizzleTaskMoveRecovery {
  constructor(private readonly database: TaskerDatabase) {}

  async reverse(
    manifestId: string,
    options: { dryRun?: boolean } = {},
  ): Promise<ReverseTaskMoveResult> {
    const normalizedManifestId = manifestId.trim();
    if (!normalizedManifestId) {
      throw new HTTPException(400, { message: "Manifest ID is required" });
    }
    const [identity] = await this.database
      .select({
        id: taskMoveManifestTable.id,
        sourceProjectId: taskMoveManifestTable.sourceProjectId,
        destinationProjectId: taskMoveManifestTable.destinationProjectId,
      })
      .from(taskMoveManifestTable)
      .where(eq(taskMoveManifestTable.id, normalizedManifestId))
      .limit(1);
    if (!identity) throw new HTTPException(404, { message: "Move manifest not found" });

    for (let attempt = 1; attempt <= 3; attempt += 1) {
      try {
        return await this.database.transaction(
          async (transaction) => {
            const database = transaction as unknown as TaskerDatabase;
            await acquireProjectTransactionLocks(
              database,
              [identity.sourceProjectId, identity.destinationProjectId],
              "exclusive",
            );
            const [manifest] = await database
              .select({
                id: taskMoveManifestTable.id,
                rootTaskId: taskMoveManifestTable.rootTaskId,
                sourceProjectId: taskMoveManifestTable.sourceProjectId,
                destinationProjectId: taskMoveManifestTable.destinationProjectId,
                actorUserId: taskMoveManifestTable.actorUserId,
                beforeState: taskMoveManifestTable.beforeState,
                afterState: taskMoveManifestTable.afterState,
                status: taskMoveManifestTable.status,
              })
              .from(taskMoveManifestTable)
              .where(eq(taskMoveManifestTable.id, normalizedManifestId))
              .limit(1)
              .for("update", { of: lockTarget(taskMoveManifestTable) });
            if (!manifest) {
              throw new HTTPException(404, { message: "Move manifest not found" });
            }
            if (manifest.status !== "committed") {
              recoveryConflict(
                "TASK_MOVE_ALREADY_REVERSED",
                "This move manifest is not in committed state.",
              );
            }
            if (
              manifest.sourceProjectId !== identity.sourceProjectId ||
              manifest.destinationProjectId !== identity.destinationProjectId
            ) {
              recoveryConflict(
                "TASK_MOVE_MANIFEST_DRIFT",
                "Move manifest project identity changed during recovery.",
              );
            }
            const beforeState = parseMoveManifestState(
              manifest.beforeState,
              "before_state",
            );
            const afterState = parseMoveManifestState(
              manifest.afterState,
              "after_state",
            );
            exact(
              beforeState.closureTaskIds.slice().sort(),
              afterState.closureTaskIds.slice().sort(),
              "TASK_MOVE_MANIFEST_INVALID",
              "Move manifest closure sets disagree.",
            );

            const committedManifests = await database
              .select({
                id: taskMoveManifestTable.id,
                afterState: taskMoveManifestTable.afterState,
              })
              .from(taskMoveManifestTable)
              .where(eq(taskMoveManifestTable.status, "committed"))
              .orderBy(
                desc(taskMoveManifestTable.createdAt),
                desc(taskMoveManifestTable.id),
              );
            for (const taskId of afterState.closureTaskIds) {
              const latest = committedManifests.find((candidate) => {
                const state = parseMoveManifestState(
                  candidate.afterState,
                  "after_state",
                );
                return state.closureTaskIds.includes(taskId);
              });
              if (latest?.id !== manifest.id) {
                recoveryConflict(
                  "TASK_MOVE_LIFO_CONFLICT",
                  "A later overlapping move must be reversed first.",
                );
              }
            }

            const projects = await database
              .select({
                id: liaProjectTable.id,
                publicId: liaProjectTable.projectPublicId,
                organizationPublicId: liaOrganizationTable.publicId,
              })
              .from(liaProjectTable)
              .innerJoin(
                liaOrganizationTable,
                eq(liaOrganizationTable.id, liaProjectTable.organizationId),
              )
              .where(
                inArray(liaProjectTable.id, [
                  manifest.sourceProjectId,
                  manifest.destinationProjectId,
                ]),
              )
              .for("share");
            const sourceProject = projects.find(
              (project) => project.id === manifest.sourceProjectId,
            );
            const destinationProject = projects.find(
              (project) => project.id === manifest.destinationProjectId,
            );
            if (!sourceProject || !destinationProject) {
              recoveryConflict(
                "TASK_MOVE_PROJECT_MISSING",
                "A project recorded by this move no longer exists.",
              );
            }
            const liveSourceProject = sourceProject!;
            const liveDestinationProject = destinationProject!;

            const destinationTasks = await database
              .select({
                id: taskTable.id,
                projectId: taskTable.projectId,
                number: taskTable.number,
                status: taskTable.status,
                columnId: taskTable.columnId,
                position: taskTable.position,
                assigneeId: taskTable.userId,
                description: taskTable.description,
              })
              .from(taskTable)
              .where(eq(taskTable.projectId, manifest.destinationProjectId))
              .orderBy(asc(taskTable.id))
              .for("update", { of: lockTarget(taskTable) });
            const currentClosureTasks = destinationTasks.filter((task) =>
              afterState.closureTaskIds.includes(task.id),
            );
            if (currentClosureTasks.length !== afterState.closureTaskIds.length) {
              recoveryConflict(
                "TASK_MOVE_TASK_MISSING",
                "A moved task is missing from the destination project.",
              );
            }
            const currentTaskStates = sorted(
              currentClosureTasks.map((task) => ({
                taskId: task.id,
                projectId: task.projectId,
                number: task.number,
                status: task.status,
                columnId: task.columnId,
                position: task.position,
                assigneeId: task.assigneeId,
              })),
            );
            exact(
              currentTaskStates,
              sorted(afterState.tasks.slice()),
              "TASK_MOVE_AFTER_STATE_DRIFT",
              "A moved task changed after the move; automatic reversal is unsafe.",
            );

            const relations = await database
              .select({
                id: taskRelationTable.id,
                sourceTaskId: taskRelationTable.sourceTaskId,
                targetTaskId: taskRelationTable.targetTaskId,
                relationType: taskRelationTable.relationType,
              })
              .from(taskRelationTable)
              .where(
                or(
                  inArray(taskRelationTable.sourceTaskId, afterState.closureTaskIds),
                  inArray(taskRelationTable.targetTaskId, afterState.closureTaskIds),
                ),
              )
              .orderBy(asc(taskRelationTable.id))
              .for("update", { of: lockTarget(taskRelationTable) });
            exact(
              relations,
              afterState.relations,
              "TASK_MOVE_TOPOLOGY_DRIFT",
              "Task relation topology changed after the move.",
            );
            const currentClosure = deriveSafeMoveClosure({
              rootTaskId: manifest.rootTaskId,
              sourceTaskIds: new Set(destinationTasks.map((task) => task.id)),
              relations,
            });
            exact(
              currentClosure.slice().sort(),
              afterState.closureTaskIds.slice().sort(),
              "TASK_MOVE_CLOSURE_DRIFT",
              "Task hierarchy closure changed after the move.",
            );

            const expectedNotificationIds = afterState.notifications.map(
              ({ id }) => id,
            );
            const [activities, comments, externalLinks, labels, notifications] =
              await Promise.all([
                database
                  .select({
                    id: activityTable.id,
                    taskId: activityTable.taskId,
                    content: activityTable.content,
                    eventData: activityTable.eventData,
                    externalUrl: activityTable.externalUrl,
                    externalUserAvatar: activityTable.externalUserAvatar,
                  })
                  .from(activityTable)
                  .where(inArray(activityTable.taskId, afterState.closureTaskIds))
                  .for("update", { of: lockTarget(activityTable) }),
                database
                  .select({
                    id: commentTable.id,
                    taskId: commentTable.taskId,
                    content: commentTable.content,
                  })
                  .from(commentTable)
                  .where(inArray(commentTable.taskId, afterState.closureTaskIds))
                  .for("update", { of: lockTarget(commentTable) }),
                database
                  .select({
                    id: externalLinkTable.id,
                    taskId: externalLinkTable.taskId,
                    title: externalLinkTable.title,
                    url: externalLinkTable.url,
                  })
                  .from(externalLinkTable)
                  .where(inArray(externalLinkTable.taskId, afterState.closureTaskIds))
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
                  .where(inArray(labelTable.taskId, afterState.closureTaskIds))
                  .for("update", { of: lockTarget(labelTable) }),
                database
                  .select({
                    id: notificationTable.id,
                    projectId: notificationTable.projectId,
                    taskId: notificationTable.taskId,
                    title: notificationTable.title,
                    content: notificationTable.content,
                    eventData: notificationTable.eventData,
                  })
                  .from(notificationTable)
                  .where(
                    or(
                      inArray(notificationTable.id, expectedNotificationIds),
                      inArray(notificationTable.taskId, afterState.closureTaskIds),
                    ),
                  )
                  .for("update", { of: lockTarget(notificationTable) }),
              ]);

            const currentLabels = sorted(
              labels.map((label) => ({
                id: label.id,
                taskId: label.taskId as string,
                projectId: label.projectId,
                name: label.name,
                color: label.color,
              })),
            );
            exact(
              currentLabels,
              sorted(afterState.labelAssignments.slice()),
              "TASK_MOVE_LABEL_DRIFT",
              "Task label assignments changed after the move.",
            );
            const currentNotificationLinks = sorted(
              notifications.map((notification) => ({
                id: notification.id,
                projectId: notification.projectId,
                taskId: notification.taskId,
              })),
            );
            exact(
              currentNotificationLinks,
              sorted(afterState.notifications.slice()),
              "TASK_MOVE_NOTIFICATION_DRIFT",
              "Task notification linkage changed after the move.",
            );
            requireRecordedIds(
              activities.map(({ id }) => id),
              afterState.carriedRowIds.activityIds,
              "activity",
            );
            requireRecordedIds(
              comments.map(({ id }) => id),
              afterState.carriedRowIds.commentIds,
              "comment",
            );
            requireRecordedIds(
              externalLinks.map(({ id }) => id),
              afterState.carriedRowIds.externalLinkIds,
              "external-link",
            );
            exact(
              labels.map(({ id }) => id).sort(),
              afterState.carriedRowIds.labelAssignmentIds.slice().sort(),
              "TASK_MOVE_LABEL_DRIFT",
              "Task label row set changed after the move.",
            );
            exact(
              notifications.map(({ id }) => id).sort(),
              afterState.carriedRowIds.notificationIds.slice().sort(),
              "TASK_MOVE_NOTIFICATION_DRIFT",
              "Task notification row set changed after the move.",
            );

            const generatedLabels =
              afterState.createdDestinationLabelIds.length === 0
                ? []
                : await database
                    .select({
                      id: labelTable.id,
                      projectId: labelTable.projectId,
                      name: labelTable.name,
                      color: labelTable.color,
                      taskId: labelTable.taskId,
                    })
                    .from(labelTable)
                    .where(
                      inArray(
                        labelTable.id,
                        afterState.createdDestinationLabelIds,
                      ),
                    )
                    .for("update", { of: lockTarget(labelTable) });
            exact(
              sorted(
                generatedLabels.map(({ id, projectId, name, color }) => ({
                  id,
                  projectId,
                  name,
                  color,
                })),
              ),
              sorted(afterState.createdDestinationLabels.slice()),
              "TASK_MOVE_GENERATED_LABEL_DRIFT",
              "A destination label created by the move changed or is missing.",
            );
            const carriedAssignmentIds = new Set(
              afterState.labelAssignments.map(({ id }) => id),
            );
            for (const palette of generatedLabels) {
              const rowsWithName = await database
                .select({ id: labelTable.id })
                .from(labelTable)
                .where(
                  and(
                    eq(labelTable.projectId, manifest.destinationProjectId),
                    eq(labelTable.name, palette.name),
                  ),
                )
                .for("update", { of: lockTarget(labelTable) });
              if (
                hasExternalGeneratedLabelReference(
                  palette.id,
                  rowsWithName,
                  carriedAssignmentIds,
                )
              ) {
                recoveryConflict(
                  "TASK_MOVE_GENERATED_LABEL_REFERENCED",
                  "A destination label created by the move is now in use.",
                );
              }
            }

            const renderableValues: unknown[] = [
              ...currentClosureTasks.map((task) => task.description),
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
                  liveDestinationProject.organizationPublicId,
                  liveDestinationProject.publicId,
                ),
              )
            ) {
              recoveryConflict(
                "TASK_MOVE_REVERSE_ASSET_SCOPE_CONFLICT",
                "Destination-project Asset content cannot be carried back automatically.",
              );
            }

            const sourceTasks = await database
              .select({ id: taskTable.id, number: taskTable.number })
              .from(taskTable)
              .where(eq(taskTable.projectId, manifest.sourceProjectId))
              .for("update", { of: lockTarget(taskTable) });
            const restoredNumbers = new Set(
              beforeState.tasks.flatMap((task) =>
                task.number === null ? [] : [task.number],
              ),
            );
            if (
              sourceTasks.some(
                (task) =>
                  task.number !== null && restoredNumbers.has(task.number),
              )
            ) {
              recoveryConflict(
                "TASK_MOVE_SOURCE_NUMBER_CONFLICT",
                "A source-project task now uses a number required by this reversal.",
              );
            }
            const sourceColumnIds = beforeState.tasks.flatMap((task) =>
              task.columnId ? [task.columnId] : [],
            );
            if (sourceColumnIds.length > 0) {
              const sourceColumns = await database
                .select({ id: columnTable.id })
                .from(columnTable)
                .where(
                  and(
                    eq(columnTable.projectId, manifest.sourceProjectId),
                    inArray(columnTable.id, sourceColumnIds),
                  ),
                )
                .for("share");
              if (
                new Set(sourceColumns.map(({ id }) => id)).size !==
                new Set(sourceColumnIds).size
              ) {
                recoveryConflict(
                  "TASK_MOVE_SOURCE_WORKFLOW_DRIFT",
                  "A source workflow column required by this reversal is missing.",
                );
              }
            }

            const result: ReverseTaskMoveResult = {
              manifestId: manifest.id,
              dryRun: options.dryRun ?? false,
              restoredTaskCount: beforeState.tasks.length,
              restoredLabelCount: beforeState.labelAssignments.length,
              restoredNotificationCount: beforeState.notifications.length,
              detachedCreatedNotificationCount:
                afterState.createdNotificationIds.length,
              deletedGeneratedLabelCount:
                afterState.createdDestinationLabelIds.length,
              compensatingActivityCount: beforeState.tasks.length,
            };
            if (options.dryRun) return result;

            for (const state of beforeState.tasks) {
              const [updated] = await database
                .update(taskTable)
                .set({
                  projectId: state.projectId,
                  number: state.number,
                  status: state.status,
                  columnId: state.columnId,
                  position: state.position,
                  userId: state.assigneeId,
                })
                .where(
                  and(
                    eq(taskTable.id, state.taskId),
                    eq(taskTable.projectId, manifest.destinationProjectId),
                  ),
                )
                .returning({ id: taskTable.id });
              if (!updated) {
                recoveryConflict(
                  "TASK_MOVE_REVERSE_TASK_DRIFT",
                  "A moved task changed during reversal.",
                );
              }
            }
            for (const state of beforeState.labelAssignments) {
              const [updated] = await database
                .update(labelTable)
                .set({
                  projectId: state.projectId,
                  name: state.name,
                  color: state.color,
                })
                .where(eq(labelTable.id, state.id))
                .returning({ id: labelTable.id });
              if (!updated) {
                recoveryConflict(
                  "TASK_MOVE_REVERSE_LABEL_DRIFT",
                  "A label assignment changed during reversal.",
                );
              }
            }
            for (const state of beforeState.notifications) {
              const [updated] = await database
                .update(notificationTable)
                .set({ projectId: state.projectId, taskId: state.taskId })
                .where(eq(notificationTable.id, state.id))
                .returning({ id: notificationTable.id });
              if (!updated) {
                recoveryConflict(
                  "TASK_MOVE_REVERSE_NOTIFICATION_DRIFT",
                  "A notification changed during reversal.",
                );
              }
            }
            if (afterState.createdNotificationIds.length > 0) {
              await database
                .update(notificationTable)
                .set({ taskId: null })
                .where(
                  inArray(
                    notificationTable.id,
                    afterState.createdNotificationIds,
                  ),
                );
            }
            await database.insert(activityTable).values(
              beforeState.tasks.map((task) => ({
                id: randomUUID(),
                taskId: task.taskId,
                type: "move_reversed",
                userId: manifest.actorUserId,
                eventData: {
                  manifestId: manifest.id,
                  fromProjectId: liveDestinationProject.publicId,
                  toProjectId: liveSourceProject.publicId,
                },
              })),
            );
            if (afterState.createdDestinationLabelIds.length > 0) {
              await database
                .delete(labelTable)
                .where(
                  inArray(
                    labelTable.id,
                    afterState.createdDestinationLabelIds,
                  ),
                );
            }
            const [updatedManifest] = await database
              .update(taskMoveManifestTable)
              .set({ status: "reversed", reversedAt: new Date() })
              .where(
                and(
                  eq(taskMoveManifestTable.id, manifest.id),
                  eq(taskMoveManifestTable.status, "committed"),
                ),
              )
              .returning({ id: taskMoveManifestTable.id });
            if (!updatedManifest) {
              recoveryConflict(
                "TASK_MOVE_ALREADY_REVERSED",
                "Move manifest changed during reversal.",
              );
            }
            return result;
          },
          { isolationLevel: "serializable" },
        );
      } catch (error) {
        const transactionErrorCode = postgresErrorCode(error);
        const retryableTransactionConflict =
          transactionErrorCode === "40001" || transactionErrorCode === "40P01";
        if (retryableTransactionConflict && attempt < 3) continue;
        if (retryableTransactionConflict) {
          recoveryConflict(
            "TASK_MOVE_REVERSE_SERIALIZATION_EXHAUSTED",
            "The reversal conflicted with another change. Try again.",
          );
        }
        throw error;
      }
    }
    throw new TaskMoveContractError(
      409,
      "TASK_MOVE_REVERSE_SERIALIZATION_EXHAUSTED",
      "The reversal conflicted with another change. Try again.",
    );
  }
}
