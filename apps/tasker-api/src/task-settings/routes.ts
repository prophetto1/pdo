import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export type TaskSettingsView = {
  projectId: string;
  taskKey: string;
};

export interface TaskSettingsService {
  getSettings(
    context: TaskerAuthorizationContext,
  ): Promise<TaskSettingsView>;
  updateTaskKey(
    context: TaskerAuthorizationContext,
    taskKey: string,
  ): Promise<TaskSettingsView>;
}

const scopedProject = (
  context: TaskerAuthorizationContext,
  projectPublicId: string,
) => context.projectPublicId === projectPublicId;

const canWrite = (context: TaskerAuthorizationContext) =>
  context.membershipRole === "owner" || context.membershipRole === "editor";

const scopeForbidden = () => ({
  error: "Tasker session does not match the requested Lia project.",
});

const writeForbidden = () => ({
  error: "Tasker write access requires a Lia project owner or editor.",
});

export const normalizeTaskKey = (value: string): string =>
  value.trim().toUpperCase();

export const isValidTaskKey = (value: string): boolean =>
  /^[A-Z0-9]{2,8}$/.test(value);

export const createTaskSettingsRoutes = (service: TaskSettingsService) => {
  const routes = new Hono<TaskerHonoEnvironment>();

  routes.get("/:projectId", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!scopedProject(authorization, context.req.param("projectId"))) {
      return context.json(scopeForbidden(), 403);
    }
    return context.json(await service.getSettings(authorization));
  });

  routes.put("/:projectId", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!scopedProject(authorization, context.req.param("projectId"))) {
      return context.json(scopeForbidden(), 403);
    }
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);

    let payload: unknown;
    try {
      payload = await context.req.json();
    } catch {
      return context.json({ error: "A valid JSON body is required." }, 400);
    }
    const rawTaskKey =
      typeof payload === "object" &&
      payload !== null &&
      "taskKey" in payload &&
      typeof payload.taskKey === "string"
        ? payload.taskKey
        : "";
    const taskKey = normalizeTaskKey(rawTaskKey);
    if (!isValidTaskKey(taskKey)) {
      return context.json(
        { error: "Task key must contain 2-8 letters or digits." },
        400,
      );
    }
    return context.json(await service.updateTaskKey(authorization, taskKey));
  });

  return routes;
};
