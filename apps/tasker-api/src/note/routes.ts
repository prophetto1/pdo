import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export type NoteView = {
  id: string;
  title: string;
  description: string;
  archivedAt: string | null;
  createdByUserId: string;
  createdAt: string;
  updatedAt: string;
};

export type CreateNoteInput = {
  title?: string;
  description?: string;
};

export type UpdateNoteInput = {
  title?: string;
  description?: string;
};

export interface NoteService {
  listNotes(
    context: TaskerAuthorizationContext,
    options?: { includeArchived?: boolean },
  ): Promise<NoteView[]>;
  getNote(
    context: TaskerAuthorizationContext,
    noteId: string,
  ): Promise<NoteView>;
  createNote(
    context: TaskerAuthorizationContext,
    input: CreateNoteInput,
  ): Promise<NoteView>;
  updateNote(
    context: TaskerAuthorizationContext,
    noteId: string,
    input: UpdateNoteInput,
  ): Promise<NoteView>;
  archiveNote(
    context: TaskerAuthorizationContext,
    noteId: string,
  ): Promise<NoteView>;
  restoreNote(
    context: TaskerAuthorizationContext,
    noteId: string,
  ): Promise<NoteView>;
}

const canWrite = (context: TaskerAuthorizationContext) =>
  context.membershipRole === "owner" || context.membershipRole === "editor";

const writeForbidden = () => ({
  error: "Tasker write access requires a Lia project owner or editor.",
});

const readRecord = async (request: Request): Promise<Record<string, unknown>> => {
  const payload: unknown = await request.json();
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    throw new Error("Invalid note payload");
  }
  return payload as Record<string, unknown>;
};

const optionalStringField = (
  payload: Record<string, unknown>,
  key: string,
): string | undefined => {
  const value = payload[key];
  if (value === undefined) return undefined;
  if (typeof value !== "string") throw new Error(`Invalid ${key}`);
  return value;
};

export const createNoteRoutes = (service: NoteService) => {
  const routes = new Hono<TaskerHonoEnvironment>();

  routes.get("/", async (context) => {
    const includeArchived =
      context.req.query("includeArchived") === "true";
    return context.json(
      await service.listNotes(context.get("taskerAuthorization"), {
        includeArchived,
      }),
    );
  });

  routes.post("/", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.createNote(authorization, {
        title: optionalStringField(payload, "title"),
        description: optionalStringField(payload, "description"),
      }),
      201,
    );
  });

  routes.get("/:id", async (context) =>
    context.json(
      await service.getNote(
        context.get("taskerAuthorization"),
        context.req.param("id"),
      ),
    ),
  );

  routes.patch("/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const payload = await readRecord(context.req.raw);
    return context.json(
      await service.updateNote(authorization, context.req.param("id"), {
        title: optionalStringField(payload, "title"),
        description: optionalStringField(payload, "description"),
      }),
    );
  });

  routes.delete("/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    return context.json(
      await service.archiveNote(authorization, context.req.param("id")),
    );
  });

  routes.post("/:id/restore", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    return context.json(
      await service.restoreNote(authorization, context.req.param("id")),
    );
  });

  return routes;
};
