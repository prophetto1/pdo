import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import {
  emitTaskerStructuredLogBestEffort,
  emitTaskerStructuredLog,
  type TaskerNotificationMutatedLog,
  type TaskerStructuredLogWriter,
} from "../observability.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export const NOTIFICATION_TYPES = [
  "task_created",
  "task_status_changed",
  "task_assignee_changed",
  "task_mention",
  "task_moved",
  "due_date_reminder",
  "task_overdue",
] as const;

export type NotificationType = (typeof NOTIFICATION_TYPES)[number];

export type NotificationView = {
  id: string;
  type: NotificationType;
  title: string | null;
  content: string | null;
  eventData: Record<string, unknown> | null;
  isRead: boolean;
  resourceId: string | null;
  resourceType: "task" | null;
  createdAt: string;
  updatedAt: string;
};

export type NotificationFeed = {
  items: NotificationView[];
  unreadCount: number;
};

export interface NotificationService {
  listNotifications(
    context: TaskerAuthorizationContext,
    options: { limit: number; unreadOnly: boolean },
  ): Promise<NotificationFeed>;
  markRead(
    context: TaskerAuthorizationContext,
    notificationId: string,
  ): Promise<NotificationView>;
  markAllRead(
    context: TaskerAuthorizationContext,
  ): Promise<{ success: true; updatedCount: number }>;
  clearAll(
    context: TaskerAuthorizationContext,
  ): Promise<{ success: true; deletedCount: number }>;
}

const readFeedOptions = (
  url: string,
): { options?: { limit: number; unreadOnly: boolean }; error?: string } => {
  const search = new URL(url).searchParams;
  const rawLimit = search.get("limit");
  const limit = rawLimit === null ? 50 : Number(rawLimit);
  if (!Number.isInteger(limit) || limit < 1 || limit > 100) {
    return { error: "limit must be an integer from 1 through 100." };
  }

  const rawUnreadOnly = search.get("unreadOnly");
  if (
    rawUnreadOnly !== null &&
    rawUnreadOnly !== "true" &&
    rawUnreadOnly !== "false"
  ) {
    return { error: "unreadOnly must be true or false." };
  }
  return {
    options: { limit, unreadOnly: rawUnreadOnly === "true" },
  };
};

export const createNotificationRoutes = (
  service: NotificationService,
  options: { emitStructuredLog?: TaskerStructuredLogWriter } = {},
) => {
  const routes = new Hono<TaskerHonoEnvironment>();
  const logMutation = (
    authorization: TaskerAuthorizationContext,
    operation: TaskerNotificationMutatedLog["operation"],
    affectedCount: number,
  ) =>
    emitTaskerStructuredLogBestEffort(
      options.emitStructuredLog ?? emitTaskerStructuredLog,
      {
        event: "tasker.notification.mutated",
        operation,
        affectedCount,
        projectPublicId: authorization.projectPublicId,
      },
    );

  routes.get("/", async (context) => {
    const parsed = readFeedOptions(context.req.url);
    if (!parsed.options) return context.json({ error: parsed.error }, 400);
    return context.json(
      await service.listNotifications(
        context.get("taskerAuthorization"),
        parsed.options,
      ),
    );
  });

  // Declare collection routes before the parameter route so "read-all" can
  // never be interpreted as an arbitrary notification identifier.
  routes.patch("/read-all", async (context) => {
    const authorization = context.get("taskerAuthorization");
    const result = await service.markAllRead(authorization);
    logMutation(authorization, "mark-all-read", result.updatedCount);
    return context.json(result);
  });

  routes.delete("/clear-all", async (context) => {
    const authorization = context.get("taskerAuthorization");
    const result = await service.clearAll(authorization);
    logMutation(authorization, "clear-all", result.deletedCount);
    return context.json(result);
  });

  routes.patch("/:id/read", async (context) => {
    const authorization = context.get("taskerAuthorization");
    const result = await service.markRead(
      authorization,
      context.req.param("id"),
    );
    logMutation(authorization, "mark-read", 1);
    return context.json(result);
  });

  return routes;
};
