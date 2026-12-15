import { and, desc, eq, sql } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { assertCurrentProjectMembership } from "../current-project-membership.js";
import type { TaskerDatabase } from "../database/session-store.js";
import { resolveLockedRecipients } from "../database/authority.js";
import {
  liaUserTable,
  notificationTable,
  taskTable,
} from "../database/schema.js";
import { withProjectTransaction } from "../project-transaction-lock.js";
import { newlyIntroducedMentionIds } from "../utils/parse-mentions.js";
import type {
  NotificationFeed,
  NotificationType,
  NotificationView,
} from "./routes.js";

export type NotificationCreatedListener = (event: {
  organizationPublicId: string;
  projectPublicId: string;
  recipientUserIds: readonly string[];
}) => void;

const selectedNotificationFields = {
  id: notificationTable.id,
  type: notificationTable.type,
  title: notificationTable.title,
  content: notificationTable.content,
  eventData: notificationTable.eventData,
  isRead: notificationTable.isRead,
  taskId: notificationTable.taskId,
  createdAt: notificationTable.createdAt,
  updatedAt: notificationTable.updatedAt,
};

type SelectedNotification = {
  id: string;
  type: string;
  title: string | null;
  content: string | null;
  eventData: Record<string, unknown> | null;
  isRead: boolean;
  taskId: string | null;
  createdAt: Date;
  updatedAt: Date;
};

const notificationView = (
  notification: SelectedNotification,
): NotificationView => ({
  id: notification.id,
  type: notification.type as NotificationType,
  title: notification.title,
  content: notification.content,
  eventData: notification.eventData,
  isRead: notification.isRead,
  resourceId: notification.taskId,
  resourceType: notification.taskId ? "task" : null,
  createdAt: notification.createdAt.toISOString(),
  updatedAt: notification.updatedAt.toISOString(),
});

export type CreateTaskNotificationsInput = {
  recipientIds: readonly string[];
  taskId: string;
  type: NotificationType;
  title?: string | null;
  content?: string | null;
  eventData?: Record<string, unknown> | null;
  dedupeKey?: string | ((recipientId: string) => string);
  onCreated?: (recipientUserIds: readonly string[]) => void;
};

/**
 * Inserts notification rows inside an already-authorized domain transaction.
 * Recipient eligibility is deliberately re-read from Lia's live authority
 * tables so markup and caller-provided IDs never become authorization facts.
 */
export const createEligibleTaskNotifications = async (
  database: TaskerDatabase,
  context: TaskerAuthorizationContext,
  input: CreateTaskNotificationsInput,
): Promise<NotificationView[]> => {
  const requestedRecipientIds = [
    ...new Set(input.recipientIds.map((id) => id.trim()).filter(Boolean)),
  ].filter((id) => id !== context.userId);
  if (requestedRecipientIds.length === 0) return [];

  const [task] = await database
    .select({ id: taskTable.id })
    .from(taskTable)
    .where(
      and(
        eq(taskTable.id, input.taskId),
        eq(taskTable.projectId, context.projectInternalId),
      ),
    )
    .limit(1);
  if (!task) {
    throw new HTTPException(404, { message: "Task not found" });
  }

  const eligibleRows = await resolveLockedRecipients(
    database, context, requestedRecipientIds,
  );

  const eligibleRecipientIds = [
    ...new Set(eligibleRows.map(({ userId }) => userId)),
  ];
  if (eligibleRecipientIds.length === 0) return [];

  const inserted = await database
    .insert(notificationTable)
    .values(
      eligibleRecipientIds.map((recipientId) => ({
        projectId: context.projectInternalId,
        userId: recipientId,
        taskId: input.taskId,
        type: input.type,
        title: input.title ?? null,
        content: input.content ?? null,
        eventData: input.eventData ?? null,
        dedupeKey:
          typeof input.dedupeKey === "function"
            ? input.dedupeKey(recipientId)
            : input.dedupeKey ?? null,
      })),
    )
    .onConflictDoNothing()
    .returning({
      ...selectedNotificationFields,
      recipientUserId: notificationTable.userId,
    });
  input.onCreated?.(inserted.map(({ recipientUserId }) => recipientUserId));
  return inserted.map(notificationView);
};

export const createMentionNotifications = async (
  database: TaskerDatabase,
  context: TaskerAuthorizationContext,
  input: {
    taskId: string;
    taskTitle: string;
    previousContent?: string | null;
    content: string | null;
    onCreated?: (recipientUserIds: readonly string[]) => void;
  },
): Promise<NotificationView[]> => {
  const recipientIds = newlyIntroducedMentionIds(
    input.previousContent,
    input.content,
  );
  if (recipientIds.length === 0) return [];

  const [actor] = await database
    .select({ name: liaUserTable.displayName })
    .from(liaUserTable)
    .where(eq(liaUserTable.id, context.userId))
    .limit(1);
  return createEligibleTaskNotifications(database, context, {
    recipientIds,
    taskId: input.taskId,
    type: "task_mention",
    eventData: {
      taskTitle: input.taskTitle,
      mentionerName: actor?.name ?? null,
    },
    onCreated: input.onCreated,
  });
};

export class DrizzleNotificationService {
  constructor(private readonly database: TaskerDatabase) {}

  async listNotifications(
    context: TaskerAuthorizationContext,
    options: { limit: number; unreadOnly: boolean },
  ): Promise<NotificationFeed> {
    await assertCurrentProjectMembership(
      this.database,
      context,
      "read",
    );
    const recipientScope = and(
      eq(notificationTable.userId, context.userId),
      eq(notificationTable.projectId, context.projectInternalId),
    );
    const conditions = options.unreadOnly
      ? and(recipientScope, eq(notificationTable.isRead, false))
      : recipientScope;
    const [items, [{ unreadCount }]] = await Promise.all([
      this.database
        .select({
          ...selectedNotificationFields,
          taskId: taskTable.id,
        })
        .from(notificationTable)
        .leftJoin(
          taskTable,
          and(
            eq(notificationTable.taskId, taskTable.id),
            eq(notificationTable.projectId, taskTable.projectId),
          ),
        )
        .where(conditions)
        .orderBy(desc(notificationTable.createdAt), desc(notificationTable.id))
        .limit(options.limit),
      this.database
        .select({ unreadCount: sql<number>`count(*)` })
        .from(notificationTable)
        .where(
          and(
            recipientScope,
            eq(notificationTable.isRead, false),
          ),
        ),
    ]);
    return {
      items: items.map(notificationView),
      unreadCount: Number(unreadCount ?? 0),
    };
  }

  async markRead(
    context: TaskerAuthorizationContext,
    notificationId: string,
  ): Promise<NotificationView> {
    return withProjectTransaction(
      this.database,
      context,
      "read",
      async (database, liveContext) => {
        const [updated] = await database
          .update(notificationTable)
          .set({ isRead: true, updatedAt: new Date() })
          .where(
            and(
              eq(notificationTable.id, notificationId),
              eq(notificationTable.userId, liveContext.userId),
              eq(
                notificationTable.projectId,
                liveContext.projectInternalId,
              ),
            ),
          )
          .returning(selectedNotificationFields);
        if (!updated) {
          throw new HTTPException(404, { message: "Notification not found" });
        }
        return notificationView(updated);
      },
    );
  }

  async markAllRead(
    context: TaskerAuthorizationContext,
  ): Promise<{ success: true; updatedCount: number }> {
    return withProjectTransaction(
      this.database,
      context,
      "read",
      async (database, liveContext) => {
        const updated = await database
          .update(notificationTable)
          .set({ isRead: true, updatedAt: new Date() })
          .where(
            and(
              eq(notificationTable.userId, liveContext.userId),
              eq(
                notificationTable.projectId,
                liveContext.projectInternalId,
              ),
              eq(notificationTable.isRead, false),
            ),
          )
          .returning({ id: notificationTable.id });
        return { success: true, updatedCount: updated.length };
      },
    );
  }

  async clearAll(
    context: TaskerAuthorizationContext,
  ): Promise<{ success: true; deletedCount: number }> {
    return withProjectTransaction(
      this.database,
      context,
      "read",
      async (database, liveContext) => {
        const deleted = await database
          .delete(notificationTable)
          .where(
            and(
              eq(notificationTable.userId, liveContext.userId),
              eq(
                notificationTable.projectId,
                liveContext.projectInternalId,
              ),
            ),
          )
          .returning({ id: notificationTable.id });
        return { success: true, deletedCount: deleted.length };
      },
    );
  }
}
