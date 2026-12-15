import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export type ColumnView = {
  id: string;
  projectId: string;
  name: string;
  slug: string;
  position: number;
  icon: string | null;
  color: string | null;
  isFinal: boolean;
  createdAt: string;
  updatedAt: string;
};

export type CreateColumnInput = {
  name: string;
  icon?: string;
  color?: string;
  isFinal?: boolean;
};

export type UpdateColumnInput = {
  name?: string;
  icon?: string | null;
  color?: string | null;
  isFinal?: boolean;
};

export interface ColumnService {
  listColumns(
    context: TaskerAuthorizationContext,
    requestedProjectPublicId?: string,
  ): Promise<ColumnView[]>;
  createColumn(
    context: TaskerAuthorizationContext,
    input: CreateColumnInput,
  ): Promise<ColumnView>;
  reorderColumns(
    context: TaskerAuthorizationContext,
    columns: Array<{ id: string; position: number }>,
  ): Promise<ColumnView[]>;
  updateColumn(
    context: TaskerAuthorizationContext,
    columnId: string,
    input: UpdateColumnInput,
  ): Promise<ColumnView>;
  deleteColumn(
    context: TaskerAuthorizationContext,
    columnId: string,
  ): Promise<ColumnView>;
}

const scopedProject = (
  context: TaskerAuthorizationContext,
  requestedProjectPublicId: string,
) => context.projectPublicId === requestedProjectPublicId;

const canWrite = (context: TaskerAuthorizationContext) =>
  context.membershipRole === "owner" || context.membershipRole === "editor";

const writeForbidden = () => ({
  error: "Tasker write access requires a Lia project owner or editor.",
});

const readRecord = async (request: Request) => {
  const payload: unknown = await request.json();
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    throw new Error("Invalid column payload");
  }
  return payload as Record<string, unknown>;
};

const readCreateInput = async (request: Request): Promise<CreateColumnInput> => {
  const payload = await readRecord(request);
  if (typeof payload.name !== "string") {
    throw new Error("Invalid column name");
  }
  if (payload.icon !== undefined && typeof payload.icon !== "string") {
    throw new Error("Invalid column icon");
  }
  if (payload.color !== undefined && typeof payload.color !== "string") {
    throw new Error("Invalid column color");
  }
  if (payload.isFinal !== undefined && typeof payload.isFinal !== "boolean") {
    throw new Error("Invalid final-column value");
  }
  return {
    name: payload.name,
    ...(typeof payload.icon === "string" ? { icon: payload.icon } : {}),
    ...(typeof payload.color === "string" ? { color: payload.color } : {}),
    ...(typeof payload.isFinal === "boolean"
      ? { isFinal: payload.isFinal }
      : {}),
  };
};

const readUpdateInput = async (request: Request): Promise<UpdateColumnInput> => {
  const payload = await readRecord(request);
  if (payload.name !== undefined && typeof payload.name !== "string") {
    throw new Error("Invalid column name");
  }
  if (
    payload.icon !== undefined &&
    payload.icon !== null &&
    typeof payload.icon !== "string"
  ) {
    throw new Error("Invalid column icon");
  }
  if (
    payload.color !== undefined &&
    payload.color !== null &&
    typeof payload.color !== "string"
  ) {
    throw new Error("Invalid column color");
  }
  if (payload.isFinal !== undefined && typeof payload.isFinal !== "boolean") {
    throw new Error("Invalid final-column value");
  }
  return {
    ...(typeof payload.name === "string" ? { name: payload.name } : {}),
    ...(typeof payload.icon === "string" || payload.icon === null
      ? { icon: payload.icon }
      : {}),
    ...(typeof payload.color === "string" || payload.color === null
      ? { color: payload.color }
      : {}),
    ...(typeof payload.isFinal === "boolean"
      ? { isFinal: payload.isFinal }
      : {}),
  };
};

export const createColumnRoutes = (service: ColumnService) => {
  const routes = new Hono<TaskerHonoEnvironment>();

  routes.get("/:projectId", async (context) => {
    const authorization = context.get("taskerAuthorization");
    return context.json(
      await service.listColumns(
        authorization,
        context.req.param("projectId"),
      ),
    );
  });

  routes.post("/:projectId", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!scopedProject(authorization, context.req.param("projectId"))) {
      return context.json(
        { error: "Tasker session does not match the requested Lia project." },
        403,
      );
    }
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    return context.json(
      await service.createColumn(
        authorization,
        await readCreateInput(context.req.raw),
      ),
    );
  });

  routes.put("/reorder/:projectId", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!scopedProject(authorization, context.req.param("projectId"))) {
      return context.json(
        { error: "Tasker session does not match the requested Lia project." },
        403,
      );
    }
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    if (
      !Array.isArray(payload.columns) ||
      !payload.columns.every(
        (column) =>
          typeof column === "object" &&
          column !== null &&
          "id" in column &&
          typeof column.id === "string" &&
          "position" in column &&
          typeof column.position === "number",
      )
    ) {
      return context.json({ error: "Invalid column order payload." }, 400);
    }
    return context.json(
      await service.reorderColumns(
        authorization,
        payload.columns as Array<{ id: string; position: number }>,
      ),
    );
  });

  routes.put("/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    return context.json(
      await service.updateColumn(
        authorization,
        context.req.param("id"),
        await readUpdateInput(context.req.raw),
      ),
    );
  });

  routes.delete("/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    return context.json(
      await service.deleteColumn(authorization, context.req.param("id")),
    );
  });

  return routes;
};
