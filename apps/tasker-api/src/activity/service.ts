import { and, desc, eq, sql } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { lockTarget } from "../database/lock-target.js";
import type { TaskerDatabase } from "../database/session-store.js";
import { activityTable, taskTable } from "../database/schema.js";
import { taskTransactionDatabase, type TaskWriteTransaction } from "../task/write-unit.js";
import {
  createMentionNotifications,
  type NotificationCreatedListener,
} from "../notification/service.js";
import {
  emitTaskerStructuredLogBestEffort,
  emitTaskerStructuredLog,
  runTaskerBestEffort,
  type TaskerStructuredLogWriter,
} from "../observability.js";
import {
  withProjectTransaction,
  withProjectWriteTransaction,
} from "../project-transaction-lock.js";
import type {
  ActivityView,
  CreateActivityInput,
  CreateCommentInput,
  UpdateCommentInput,
} from "./routes.js";

const selectedActivityFields = {
  id: activityTable.id,
  taskId: activityTable.taskId,
  type: activityTable.type,
  userId: activityTable.userId,
  content: activityTable.content,
  eventData: activityTable.eventData,
  externalUserName: activityTable.externalUserName,
  externalUserAvatar: activityTable.externalUserAvatar,
  externalSource: activityTable.externalSource,
  externalUrl: activityTable.externalUrl,
  createdAt: activityTable.createdAt,
};

type SelectedActivity = {
  id: string;
  taskId: string;
  type: string;
  userId: string | null;
  content: string | null;
  eventData: Record<string, unknown> | null;
  externalUserName: string | null;
  externalUserAvatar: string | null;
  externalSource: string | null;
  externalUrl: string | null;
  createdAt: Date;
};

const activityView = (activity: SelectedActivity): ActivityView => ({
  ...activity,
  content: activity.content?.replace(/\n+/g, "\n") ?? null,
  createdAt: activity.createdAt.toISOString(),
});

export type NativeTaskActivityView = {
  items: ActivityView[];
  pagination: { total: number; page: number; pageSize: number; totalPages: number };
};

export class DrizzleActivityService {
  constructor(
    private readonly database: TaskerDatabase,
    private readonly onNotificationsCreated?: NotificationCreatedListener,
    private readonly emitStructuredLog: TaskerStructuredLogWriter =
      emitTaskerStructuredLog,
  ) {}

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

  private async assertTaskInProject(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<{ id: string; title: string }> {
    const [task] = await database
      .select({ id: taskTable.id, title: taskTable.title })
      .from(taskTable)
      .where(
        and(
          eq(taskTable.id, taskId),
          eq(taskTable.projectId, context.projectInternalId),
        ),
      )
      .limit(1)
      .for("share", { of: lockTarget(taskTable) });
    if (!task) throw new HTTPException(404, { message: "Task not found" });
    return task;
  }

  private async listActivitiesFromDatabase(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
    taskId: string,
    page?: { page: number; limit: number },
  ): Promise<NativeTaskActivityView> {
    const where = and(
      eq(activityTable.taskId, taskId),
      eq(taskTable.projectId, context.projectInternalId),
    );
    let total = 0;
    if (page) {
      const [row] = await database
        .select({ count: sql<number>`count(*)` })
        .from(activityTable)
        .innerJoin(taskTable, eq(activityTable.taskId, taskTable.id))
        .where(where);
      total = Number(row?.count ?? 0);
    }
    const query = database
      .select(selectedActivityFields)
      .from(activityTable)
      .innerJoin(taskTable, eq(activityTable.taskId, taskTable.id))
      .where(where)
      .orderBy(
        desc(activityTable.createdAt),
        ...(page ? [desc(activityTable.id)] : []),
      );
    const activities = page
      ? await query
          .limit(page.limit)
          .offset(sql.placeholder("nativeActivityOffset"))
          .execute({ nativeActivityOffset: ((BigInt(page.page) - 1n) * BigInt(page.limit)).toString() })
      : await query;
    return {
      items: activities.map(activityView),
      pagination: page
        ? {
            total,
            page: page.page,
            pageSize: page.limit,
            totalPages: Math.max(1, Math.ceil(total / page.limit)),
          }
        : {
            total: activities.length,
            page: 1,
            pageSize: activities.length,
            totalPages: 1,
          },
    };
  }

  async listActivities(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<ActivityView[]> {
    return withProjectTransaction(
      this.database,
      context,
      "read",
      async (database, liveContext) =>
        (await this.listActivitiesFromDatabase(database, liveContext, taskId))
          .items,
    );
  }

  async listActivitiesInTransaction(
    transaction: TaskWriteTransaction,
    context: TaskerAuthorizationContext,
    taskId: string,
    page: { page: number; limit: number },
  ): Promise<NativeTaskActivityView> {
    return this.listActivitiesFromDatabase(
      taskTransactionDatabase(transaction),
      context,
      taskId,
      page,
    );
  }

  async createActivity(
    context: TaskerAuthorizationContext,
    input: CreateActivityInput,
  ): Promise<ActivityView> {
    const startedAt = Date.now();
    const notificationRecipients = new Set<string>();
    let notificationCount = 0;
    const result = await withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const task = await this.assertTaskInProject(
          database,
          liveContext,
          input.taskId,
        );
        const [created] = await database
          .insert(activityTable)
          .values({
            taskId: input.taskId,
            type: input.type,
            userId: liveContext.userId,
            content: input.message,
            eventData: input.eventData ?? null,
          })
          .returning(selectedActivityFields);
        if (!created) {
          throw new HTTPException(500, { message: "Failed to create activity" });
        }
        await createMentionNotifications(database, liveContext, {
          taskId: input.taskId,
          taskTitle: task.title,
          content: input.message,
          onCreated: (ids) => {
            notificationCount += ids.length;
            for (const id of ids) notificationRecipients.add(id);
          },
        });
        return activityView(created);
      },
    );
    this.emitNotificationInvalidation(
      context,
      notificationRecipients,
    );
    emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
      event: "tasker.mutation.committed",
      operation: "activity.create",
      projectPublicId: context.projectPublicId,
      taskCount: 1,
      activityCount: 1,
      notificationCount,
      elapsedMs: Date.now() - startedAt,
    });
    return result;
  }

  async createComment(
    context: TaskerAuthorizationContext,
    input: CreateCommentInput,
  ): Promise<ActivityView> {
    const startedAt = Date.now();
    const notificationRecipients = new Set<string>();
    let notificationCount = 0;
    const result = await withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const task = await this.assertTaskInProject(
          database,
          liveContext,
          input.taskId,
        );
        const [created] = await database
          .insert(activityTable)
          .values({
            taskId: input.taskId,
            type: "comment",
            userId: liveContext.userId,
            content: input.comment,
          })
          .returning(selectedActivityFields);
        if (!created) {
          throw new HTTPException(500, { message: "Failed to create activity" });
        }
        await createMentionNotifications(database, liveContext, {
          taskId: input.taskId,
          taskTitle: task.title,
          content: input.comment,
          onCreated: (ids) => {
            notificationCount += ids.length;
            for (const id of ids) notificationRecipients.add(id);
          },
        });
        return activityView(created);
      },
    );
    this.emitNotificationInvalidation(
      context,
      notificationRecipients,
    );
    emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
      event: "tasker.mutation.committed",
      operation: "comment.create",
      projectPublicId: context.projectPublicId,
      taskCount: 1,
      activityCount: 1,
      notificationCount,
      elapsedMs: Date.now() - startedAt,
    });
    return result;
  }

  private async assertOwnComment(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
    activityId: string,
  ): Promise<{
    id: string;
    taskId: string;
    content: string | null;
    taskTitle: string;
  }> {
    const [candidate] = await database
      .select({ taskId: activityTable.taskId })
      .from(activityTable)
      .where(
        and(
          eq(activityTable.id, activityId),
          eq(activityTable.userId, context.userId),
          eq(activityTable.type, "comment"),
        ),
      )
      .limit(1);
    if (!candidate) {
      throw new HTTPException(404, {
        message: "Comment not found or you are not the author",
      });
    }

    // Preserve the global task -> activity lock order used by task deletion.
    // The initial discovery is revalidated after both authority rows are held.
    const [task] = await database
      .select({
        id: taskTable.id,
        title: taskTable.title,
      })
      .from(taskTable)
      .where(
        and(
          eq(taskTable.id, candidate.taskId),
          eq(taskTable.projectId, context.projectInternalId),
        ),
      )
      .limit(1)
      .for("share", { of: lockTarget(taskTable) });
    if (!task) {
      throw new HTTPException(404, {
        message: "Comment not found or you are not the author",
      });
    }

    const [comment] = await database
      .select({
        id: activityTable.id,
        taskId: activityTable.taskId,
        content: activityTable.content,
      })
      .from(activityTable)
      .where(
        and(
          eq(activityTable.id, activityId),
          eq(activityTable.taskId, task.id),
          eq(activityTable.userId, context.userId),
          eq(activityTable.type, "comment"),
        ),
      )
      .limit(1)
      .for("update", { of: lockTarget(activityTable) });
    if (!comment) {
      throw new HTTPException(404, {
        message: "Comment not found or you are not the author",
      });
    }
    return { ...comment, taskTitle: task.title };
  }

  async updateComment(
    context: TaskerAuthorizationContext,
    input: UpdateCommentInput,
  ): Promise<ActivityView> {
    const startedAt = Date.now();
    const notificationRecipients = new Set<string>();
    let notificationCount = 0;
    const result = await withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const existing = await this.assertOwnComment(
          database,
          liveContext,
          input.activityId,
        );
        const [updated] = await database
          .update(activityTable)
          .set({ content: input.comment })
          .where(
            and(
              eq(activityTable.id, input.activityId),
              eq(activityTable.userId, liveContext.userId),
              eq(activityTable.type, "comment"),
            ),
          )
          .returning(selectedActivityFields);
        if (!updated) {
          throw new HTTPException(404, {
            message: "Comment not found or you are not the author",
          });
        }
        if (updated.content !== existing.content) {
          await createMentionNotifications(database, liveContext, {
            taskId: existing.taskId,
            taskTitle: existing.taskTitle,
            previousContent: existing.content,
            content: updated.content,
            onCreated: (ids) => {
              notificationCount += ids.length;
              for (const id of ids) notificationRecipients.add(id);
            },
          });
        }
        return activityView(updated);
      },
    );
    this.emitNotificationInvalidation(
      context,
      notificationRecipients,
    );
    emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
      event: "tasker.mutation.committed",
      operation: "comment.update",
      projectPublicId: context.projectPublicId,
      taskCount: 1,
      activityCount: 1,
      notificationCount,
      elapsedMs: Date.now() - startedAt,
    });
    return result;
  }

  async deleteComment(
    context: TaskerAuthorizationContext,
    activityId: string,
  ): Promise<ActivityView> {
    const startedAt = Date.now();
    const result = await withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        await this.assertOwnComment(database, liveContext, activityId);
        const [deleted] = await database
          .delete(activityTable)
          .where(
            and(
              eq(activityTable.id, activityId),
              eq(activityTable.userId, liveContext.userId),
              eq(activityTable.type, "comment"),
            ),
          )
          .returning(selectedActivityFields);
        if (!deleted) {
          throw new HTTPException(404, {
            message: "Comment not found or you are not the author",
          });
        }
        return activityView(deleted);
      },
    );
    emitTaskerStructuredLogBestEffort(this.emitStructuredLog, {
      event: "tasker.mutation.committed",
      operation: "comment.delete",
      projectPublicId: context.projectPublicId,
      taskCount: 1,
      activityCount: 1,
      notificationCount: 0,
      elapsedMs: Date.now() - startedAt,
    });
    return result;
  }
}
