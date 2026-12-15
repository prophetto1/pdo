import { randomUUID } from "node:crypto";
import { Hono, type Context } from "hono";
import { bodyLimit } from "hono/body-limit";
import type { ContentfulStatusCode } from "hono/utils/http-status";

import type { createLiaTaskCoordinator } from "./lia-task-command.js";
import { LiaTaskFailure } from "./lia-task-failure.js";
import { LiaTaskRequestError, parseLiaTaskRequest, type LiaTaskRequest } from "./lia-task-request.js";
import type { TaskerHonoEnvironment } from "./session-auth.js";

const resource = "/:organizationPublicId/projects/:projectPublicId/tasks";
const maxBody = 6 * 1024 * 1024;
type RouteContext = Context<TaskerHonoEnvironment>;

function readQuery(request: Request) {
  const query: Record<string, string | number | boolean> = Object.create(null);
  for (const [key, value] of new URL(request.url).searchParams) {
    if (Object.hasOwn(query, key) || !value) throw new LiaTaskRequestError();
    if (key === "limit" || key === "page") {
      if (!/^\d+$/.test(value)) throw new LiaTaskRequestError();
      query[key] = Number(value);
    } else if (key === "include_description") {
      if (value !== "true" && value !== "false") throw new LiaTaskRequestError();
      query[key] = value === "true";
    } else {
      query[key] = value;
    }
  }
  return query;
}

function taskLocation(path: string, taskId: string) {
  return `${path}/${taskId}`;
}

export function createPdoTaskerRoutes(execute: ReturnType<typeof createLiaTaskCoordinator>) {
  const routes = new Hono<TaskerHonoEnvironment>();

  function operation(operationId: LiaTaskRequest["operationId"]) {
    return async (context: RouteContext) => {
      const referenceId = randomUUID();
      const scoped = context.get("taskerAuthorization");
      const write = context.req.method === "POST" || context.req.method === "PATCH";
      const commandId = write ? context.req.header("Idempotency-Key") : undefined;
      const taskId = context.req.param("taskId");
      const base = `/api/o/${encodeURIComponent(scoped.organizationPublicId)}/projects/${encodeURIComponent(scoped.projectPublicId)}/tasks`;

      context.header("Cache-Control", "private, no-store");
      try {
        if (scoped.organizationPublicId !== context.req.param("organizationPublicId") ||
            scoped.projectPublicId !== context.req.param("projectPublicId")) {
          throw new LiaTaskFailure("resource_not_found");
        }
        if (!scoped.credentialId || !scoped.sessionExpiresAt) {
          throw new LiaTaskFailure("credential_revoked");
        }
        const expires = Math.min(scoped.sessionExpiresAt.getTime(), Date.now() + 15_000);
        const assertCurrent = () => {
          if (Date.now() >= expires) throw new LiaTaskFailure("task_domain_timeout");
        };
        const body: Record<string, unknown> = {
          schema_version: 1,
          ...(taskId ? { task_id: taskId } : {}),
        };
        if (write) {
          if (!/^application\/json(?:\s*;|$)/i.test(context.req.header("Content-Type") ?? "")) {
            throw new LiaTaskRequestError();
          }
          try {
            body.payload = await context.req.json();
          } catch {
            throw new LiaTaskRequestError();
          }
          body.command_id = commandId;
        } else if (operationId === "lia_tasks_read_board_v1" || operationId === "lia_tasks_read_activity_v1") {
          body.query = readQuery(context.req.raw);
        } else if (operationId === "lia_tasks_read_command_v1") {
          body.command_id = context.req.param("commandId");
        }
        const trace = context.req.header("traceparent");
        const request = parseLiaTaskRequest({
          claims: {
            operation_id: operationId,
            access: write ? "write" : "read",
            command_id: commandId,
            credential_id: scoped.credentialId,
            credential_kind: "user_session",
            sub: `user:${scoped.userId}`,
            organization_id: scoped.organizationInternalId,
            organization_public_id: scoped.organizationPublicId,
            project_id: scoped.projectPublicId,
            project_internal_id: scoped.projectInternalId,
            request_id: referenceId,
            exp: Math.floor(expires / 1000),
            traceparent: trace && /^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$/.test(trace) ? trace : null,
          },
          bodyText: JSON.stringify(body),
          assertCurrent,
        });
        const result = await execute(request);
        if (write) {
          context.header("X-Lia-Command-Id", result.commandId);
          context.header("Idempotency-Replayed", String(result.replayed));
        }
        if (result.status === 201 && "id" in result.result) {
          context.header("Location", taskLocation(base, result.result.id));
        }
        return context.json(result.result, result.status);
      } catch (error) {
        const failure = error instanceof LiaTaskFailure
          ? error
          : error instanceof LiaTaskRequestError
            ? new LiaTaskFailure("invalid_request")
            : new LiaTaskFailure("task_internal_error", write ? "unknown" : "not_started");
        const supportReference = referenceId.replaceAll("-", "");
        context.header("X-Lia-Reference-Id", supportReference);
        context.header("X-Lia-Task-Error-Code", failure.code);
        if (commandId && /^[0-9a-f-]{36}$/.test(commandId)) {
          context.header("X-Lia-Command-Id", commandId);
        }
        if (failure.code === "command_result_expired" && failure.taskId) {
          context.header("Location", taskLocation(base, failure.taskId));
        }
        if (failure.code === "command_busy" || failure.code === "task_domain_unavailable") {
          context.header("Retry-After", "1");
        }
        return context.json({
          detail: failure.code,
          reference_id: supportReference,
          ...failure.toJSON(),
        }, failure.status as ContentfulStatusCode);
      }
    };
  }

  routes.get(`${resource}/board`, operation("lia_tasks_read_board_v1"));
  routes.get(`${resource}/commands/:commandId`, operation("lia_tasks_read_command_v1"));
  routes.get(`${resource}/:taskId/activity`, operation("lia_tasks_read_activity_v1"));
  routes.get(`${resource}/:taskId`, operation("lia_tasks_read_task_v1"));
  routes.post(resource, bodyLimit({ maxSize: maxBody }), operation("lia_tasks_create_task_v1"));
  routes.patch(`${resource}/:taskId`, bodyLimit({ maxSize: maxBody }), operation("lia_tasks_patch_task_v1"));
  return routes;
}
