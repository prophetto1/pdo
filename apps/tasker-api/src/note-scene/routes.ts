import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export type NoteSceneView = {
  projectId: string;
  /** Serialized Excalidraw scene JSON (elements + appState). */
  scene: string;
  version: number;
  updatedAt: string;
};

export type PutNoteSceneInput = {
  /** Scene JSON value (object) or pre-serialized JSON string. */
  scene: string | Record<string, unknown>;
  /** Optimistic concurrency precondition; mismatch is a 409. */
  expectedVersion: number;
};

export interface NoteSceneService {
  getScene(
    context: TaskerAuthorizationContext,
  ): Promise<NoteSceneView | null>;
  putScene(
    context: TaskerAuthorizationContext,
    input: { scene: string | Record<string, unknown>; expectedVersion: number },
  ): Promise<NoteSceneView>;
}

const MAX_SCENE_BYTES = 5 * 1024 * 1024;

const canWrite = (context: TaskerAuthorizationContext) =>
  context.membershipRole === "owner" || context.membershipRole === "editor";

const writeForbidden = () => ({
  error: "Tasker write access requires a Lia project owner or editor.",
});

export const createNoteSceneRoutes = (service: NoteSceneService) => {
  const routes = new Hono<TaskerHonoEnvironment>();

  routes.get("/", async (context) => {
    const scene = await service.getScene(context.get("taskerAuthorization"));
    return context.json(scene ?? null);
  });

  routes.put("/", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (
      authorization.membershipRole !== "owner" &&
      authorization.membershipRole !== "editor"
    ) {
      return context.json(
        { error: "Tasker write access requires a Lia project owner or editor." },
        403,
      );
    }

    const raw = await context.req.raw.text();
    if (Buffer.byteLength(raw, "utf8") > MAX_SCENE_BYTES) {
      return context.json({ error: "Scene exceeds the 5 MB size cap." }, 413);
    }

    let payload: unknown;
    try {
      payload = JSON.parse(raw);
    } catch {
      return context.json({ error: "Invalid scene payload" }, 400);
    }
    if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
      return context.json({ error: "Invalid scene payload" }, 400);
    }
    const record = payload as Record<string, unknown>;
    if (record.scene === undefined || record.scene === null) {
      return context.json({ error: "Scene payload is required." }, 400);
    }
    // Accept the scene as a JSON value (object) or a pre-serialized string;
    // both are stored as jsonb. Strings must parse as JSON.
    if (typeof record.scene === "string") {
      try {
        JSON.parse(record.scene);
      } catch {
        return context.json(
          { error: "Scene string must be valid JSON." },
          400,
        );
      }
    }
    if (
      typeof record.expectedVersion !== "number" ||
      !Number.isInteger(record.expectedVersion) ||
      record.expectedVersion < 0
    ) {
      return context.json(
        { error: "expectedVersion must be a non-negative integer." },
        400,
      );
    }

    try {
      return context.json(
        await service.putScene(authorization, {
          scene: record.scene as string | Record<string, unknown>,
          expectedVersion: record.expectedVersion,
        }),
      );
    } catch (error) {
      if (error instanceof Error && error.message === "scene-version-conflict") {
        return context.json(
          { error: "Scene was modified by another session; reload and retry." },
          409,
        );
      }
      throw error;
    }
  });

  return routes;
};
