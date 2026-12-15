import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export type LabelView = {
  id: string;
  name: string;
  color: string;
  createdAt: string;
  taskId: string | null;
  workspaceId: string;
};

export type CreateLabelInput = {
  name: string;
  color: string;
  taskId?: string;
};

export interface LabelService {
  listTaskLabels(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<LabelView[]>;
  listProjectLabels(context: TaskerAuthorizationContext): Promise<LabelView[]>;
  createLabel(
    context: TaskerAuthorizationContext,
    input: CreateLabelInput,
  ): Promise<LabelView>;
  getLabel(
    context: TaskerAuthorizationContext,
    labelId: string,
  ): Promise<LabelView>;
  assignLabel(
    context: TaskerAuthorizationContext,
    labelId: string,
    taskId: string,
  ): Promise<LabelView>;
  unassignLabel(
    context: TaskerAuthorizationContext,
    labelId: string,
  ): Promise<LabelView>;
  updateLabel(
    context: TaskerAuthorizationContext,
    labelId: string,
    input: { name: string; color: string },
  ): Promise<LabelView>;
  deleteLabel(
    context: TaskerAuthorizationContext,
    labelId: string,
  ): Promise<LabelView>;
}

const canWrite = (context: TaskerAuthorizationContext) =>
  context.membershipRole === "owner" || context.membershipRole === "editor";

const writeForbidden = () => ({
  error: "Tasker write access requires a Lia project owner or editor.",
});

const readRecord = async (request: Request): Promise<Record<string, unknown>> => {
  const payload: unknown = await request.json();
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    throw new Error("Invalid label payload");
  }
  return payload as Record<string, unknown>;
};

const stringField = (payload: Record<string, unknown>, key: string): string => {
  const value = payload[key];
  if (typeof value !== "string") throw new Error(`Invalid ${key}`);
  return value;
};

export const createLabelRoutes = (service: LabelService) => {
  const routes = new Hono<TaskerHonoEnvironment>();

  routes.get("/task/:taskId", async (context) =>
    context.json(
      await service.listTaskLabels(
        context.get("taskerAuthorization"),
        context.req.param("taskId"),
      ),
    ),
  );

  routes.get("/workspace/:workspaceId", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (context.req.param("workspaceId") !== authorization.organizationPublicId) {
      return context.json(
        { error: "Tasker session does not match the requested Lia organization." },
        403,
      );
    }
    return context.json(await service.listProjectLabels(authorization));
  });

  routes.post("/", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    if (stringField(payload, "workspaceId") !== authorization.organizationPublicId) {
      return context.json(
        { error: "Tasker session does not match the requested Lia organization." },
        403,
      );
    }
    return context.json(
      await service.createLabel(authorization, {
        name: stringField(payload, "name"),
        color: stringField(payload, "color"),
        ...(typeof payload.taskId === "string" ? { taskId: payload.taskId } : {}),
      }),
    );
  });

  routes.put("/:id/task", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.assignLabel(
        authorization,
        context.req.param("id"),
        stringField(payload, "taskId"),
      ),
    );
  });

  routes.delete("/:id/task", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    return context.json(
      await service.unassignLabel(authorization, context.req.param("id")),
    );
  });

  routes.get("/:id", async (context) =>
    context.json(
      await service.getLabel(
        context.get("taskerAuthorization"),
        context.req.param("id"),
      ),
    ),
  );

  routes.put("/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.updateLabel(authorization, context.req.param("id"), {
        name: stringField(payload, "name"),
        color: stringField(payload, "color"),
      }),
    );
  });

  routes.delete("/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    return context.json(
      await service.deleteLabel(authorization, context.req.param("id")),
    );
  });

  return routes;
};
