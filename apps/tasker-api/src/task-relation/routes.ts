import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export type RelatedTaskView = {
  id: string;
  title: string;
  status: string;
  priority: string | null;
  number: number | null;
  projectId: string;
  userId: string | null;
  assigneeName: string | null;
};

export type TaskRelationView = {
  id: string;
  sourceTaskId: string;
  targetTaskId: string;
  relationType: string;
  createdAt: string;
  sourceTask: RelatedTaskView | null;
  targetTask: RelatedTaskView | null;
};

export type CreateTaskRelationInput = {
  sourceTaskId: string;
  targetTaskId: string;
  relationType: "subtask" | "blocks" | "related";
};

export interface TaskRelationService {
  listRelations(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<TaskRelationView[]>;
  createRelation(
    context: TaskerAuthorizationContext,
    input: CreateTaskRelationInput,
  ): Promise<TaskRelationView>;
  deleteRelation(
    context: TaskerAuthorizationContext,
    relationId: string,
  ): Promise<TaskRelationView>;
}

const canWrite = (context: TaskerAuthorizationContext) =>
  context.membershipRole === "owner" || context.membershipRole === "editor";

const readRecord = async (request: Request): Promise<Record<string, unknown>> => {
  const payload: unknown = await request.json();
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    throw new Error("Invalid task relation payload");
  }
  return payload as Record<string, unknown>;
};

const stringField = (payload: Record<string, unknown>, key: string): string => {
  const value = payload[key];
  if (typeof value !== "string") throw new Error(`Invalid ${key}`);
  return value;
};

export const createTaskRelationRoutes = (service: TaskRelationService) => {
  const routes = new Hono<TaskerHonoEnvironment>();

  routes.get("/:taskId", async (context) =>
    context.json(
      await service.listRelations(
        context.get("taskerAuthorization"),
        context.req.param("taskId"),
      ),
    ),
  );

  routes.post("/", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) {
      return context.json(
        { error: "Tasker write access requires a Lia project owner or editor." },
        403,
      );
    }
    const payload = await readRecord(context.req.raw);
    const relationType = payload.relationType;
    if (
      relationType !== "subtask" &&
      relationType !== "blocks" &&
      relationType !== "related"
    ) {
      return context.json({ error: "Invalid task relation type." }, 400);
    }
    return context.json(
      await service.createRelation(authorization, {
        sourceTaskId: stringField(payload, "sourceTaskId"),
        targetTaskId: stringField(payload, "targetTaskId"),
        relationType,
      }),
    );
  });

  routes.delete("/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) {
      return context.json(
        { error: "Tasker write access requires a Lia project owner or editor." },
        403,
      );
    }
    return context.json(
      await service.deleteRelation(authorization, context.req.param("id")),
    );
  });

  return routes;
};
