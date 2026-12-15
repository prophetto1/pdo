import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export type ActivityView = {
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
  createdAt: string;
};

export type CreateActivityInput = {
  taskId: string;
  message: string | null;
  type: string;
  eventData?: Record<string, unknown> | null;
};

export type CreateCommentInput = { taskId: string; comment: string };
export type UpdateCommentInput = { activityId: string; comment: string };

export interface ActivityService {
  listActivities(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<ActivityView[]>;
  createActivity(
    context: TaskerAuthorizationContext,
    input: CreateActivityInput,
  ): Promise<ActivityView>;
  createComment(
    context: TaskerAuthorizationContext,
    input: CreateCommentInput,
  ): Promise<ActivityView>;
  updateComment(
    context: TaskerAuthorizationContext,
    input: UpdateCommentInput,
  ): Promise<ActivityView>;
  deleteComment(
    context: TaskerAuthorizationContext,
    activityId: string,
  ): Promise<ActivityView>;
}

const canWrite = (context: TaskerAuthorizationContext) =>
  context.membershipRole === "owner" || context.membershipRole === "editor";

const writeForbidden = () => ({
  error: "Tasker write access requires a Lia project owner or editor.",
});

const readRecord = async (request: Request): Promise<Record<string, unknown>> => {
  const payload: unknown = await request.json();
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    throw new Error("Invalid activity payload");
  }
  return payload as Record<string, unknown>;
};

const stringField = (payload: Record<string, unknown>, key: string): string => {
  const value = payload[key];
  if (typeof value !== "string") throw new Error(`Invalid ${key}`);
  return value;
};

export const createActivityRoutes = (service: ActivityService) => {
  const routes = new Hono<TaskerHonoEnvironment>();

  routes.get("/:taskId", async (context) =>
    context.json(
      await service.listActivities(
        context.get("taskerAuthorization"),
        context.req.param("taskId"),
      ),
    ),
  );

  routes.post("/create", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    const message = payload.message;
    const eventData = payload.eventData;
    if (typeof message !== "string" && message !== null) {
      return context.json({ error: "Invalid activity message." }, 400);
    }
    if (
      eventData !== undefined &&
      eventData !== null &&
      (typeof eventData !== "object" || Array.isArray(eventData))
    ) {
      return context.json({ error: "Invalid activity event data." }, 400);
    }
    return context.json(
      await service.createActivity(authorization, {
        taskId: stringField(payload, "taskId"),
        message,
        type: stringField(payload, "type"),
        ...(eventData === null ||
        (typeof eventData === "object" && !Array.isArray(eventData))
          ? { eventData: eventData as Record<string, unknown> | null }
          : {}),
      }),
    );
  });

  routes.post("/comment", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.createComment(authorization, {
        taskId: stringField(payload, "taskId"),
        comment: stringField(payload, "comment"),
      }),
    );
  });

  routes.put("/comment", async (context) => {
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.updateComment(context.get("taskerAuthorization"), {
        activityId: stringField(payload, "activityId"),
        comment: stringField(payload, "comment"),
      }),
    );
  });

  routes.delete("/comment", async (context) => {
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.deleteComment(
        context.get("taskerAuthorization"),
        stringField(payload, "activityId"),
      ),
    );
  });

  return routes;
};
