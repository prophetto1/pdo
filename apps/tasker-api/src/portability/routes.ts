import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";
import type {
  PortableEntityCounts,
  PortableTaskerDocument,
} from "./document.js";

export type PortableImportPreview = {
  schema: "lia.tasker.portable.v1";
  digest: string | null;
  counts: PortableEntityCounts;
  warnings: string[];
  errors: string[];
  identityMatches: string[];
  canImport: boolean;
};

export type PortableImportReceipt = {
  importBatchId: string;
  idempotencyKey: string;
  documentSha256: string;
  replayed: boolean;
  counts: {
    tasks: number;
    columnsCreated: number;
    columnsReused: number;
    labelsCreated: number;
    labelsReused: number;
    taskLabels: number;
    comments: number;
    relations: number;
    externalLinks: number;
  };
  mappings: {
    columns: Record<string, string>;
    tasks: Record<string, string>;
    labels: Record<string, string>;
    taskLabels: Record<string, string>;
    comments: Record<string, string>;
    relations: Record<string, string>;
    externalLinks: Record<string, string>;
  };
};

export interface TaskerPortabilityService {
  exportProject(
    context: TaskerAuthorizationContext,
  ): Promise<PortableTaskerDocument>;
  previewImport(
    context: TaskerAuthorizationContext,
    input: unknown,
  ): Promise<PortableImportPreview>;
  importProject(
    context: TaskerAuthorizationContext,
    input: unknown,
    idempotencyKey: string,
  ): Promise<PortableImportReceipt>;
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

const MAX_IMPORT_BYTES = 10 * 1024 * 1024;

const readJson = async (request: Request): Promise<unknown> => {
  const contentLength = Number(request.headers.get("content-length"));
  if (Number.isFinite(contentLength) && contentLength > MAX_IMPORT_BYTES) {
    throw new Error("Portable Tasker document exceeds the 10 MiB limit.");
  }
  const reader = request.body?.getReader();
  if (!reader) return JSON.parse("");
  const chunks: Uint8Array[] = [];
  let totalBytes = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      totalBytes += value.byteLength;
      if (totalBytes > MAX_IMPORT_BYTES) {
        await reader.cancel();
        throw new Error("Portable Tasker document exceeds the 10 MiB limit.");
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const body = new Uint8Array(totalBytes);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  try {
    return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(body));
  } catch (error) {
    if (error instanceof SyntaxError) throw error;
    throw new SyntaxError("Portable Tasker document must be valid UTF-8 JSON.");
  }
};

const exportFilename = (document: PortableTaskerDocument): string => {
  const date = document.exportedAt.slice(0, 10);
  const key = document.source.taskKey.replace(/[^A-Z0-9]/g, "") || "TASKER";
  return `${key}-tasker-export-${date}.json`;
};

export const createPortabilityRoutes = (service: TaskerPortabilityService) => {
  const routes = new Hono<TaskerHonoEnvironment>();

  routes.get("/export/:projectId", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!scopedProject(authorization, context.req.param("projectId"))) {
      return context.json(scopeForbidden(), 403);
    }
    const document = await service.exportProject(authorization);
    context.header(
      "Content-Disposition",
      `attachment; filename="${exportFilename(document)}"`,
    );
    return context.json(document);
  });

  routes.post("/import/:projectId/preview", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!scopedProject(authorization, context.req.param("projectId"))) {
      return context.json(scopeForbidden(), 403);
    }
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    try {
      return context.json(
        await service.previewImport(
          authorization,
          await readJson(context.req.raw),
        ),
      );
    } catch (error) {
      if (error instanceof SyntaxError) {
        return context.json({ error: "A valid JSON body is required." }, 400);
      }
      if (error instanceof Error && error.message.includes("10 MiB")) {
        return context.json({ error: error.message }, 413);
      }
      throw error;
    }
  });

  routes.post("/import/:projectId", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (!scopedProject(authorization, context.req.param("projectId"))) {
      return context.json(scopeForbidden(), 403);
    }
    if (!canWrite(authorization)) return context.json(writeForbidden(), 403);
    const idempotencyKey = context.req.header("idempotency-key")?.trim() ?? "";
    if (!idempotencyKey || idempotencyKey.length > 200) {
      return context.json(
        { error: "Idempotency-Key must contain 1-200 characters." },
        400,
      );
    }
    try {
      return context.json(
        await service.importProject(
          authorization,
          await readJson(context.req.raw),
          idempotencyKey,
        ),
      );
    } catch (error) {
      if (error instanceof SyntaxError) {
        return context.json({ error: "A valid JSON body is required." }, 400);
      }
      if (error instanceof Error && error.message.includes("10 MiB")) {
        return context.json({ error: error.message }, 413);
      }
      throw error;
    }
  });

  return routes;
};
