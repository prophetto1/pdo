/** Exact private HTTP admission. This handler is never mounted on public Hono. */
import type {
  IncomingMessage,
  RequestListener,
  ServerResponse,
} from "node:http";
import {
  LiaTaskAssertionError,
  liaTaskOperationForTarget,
  unverifiedTaskRefusalCorrelation,
  type createTaskAssertionVerifier,
  type LiaTaskAssertionClaims,
} from "./lia-task-authority.js";
import type { createLiaTaskCoordinator } from "./lia-task-command.js";
import { LiaTaskFailure } from "./lia-task-failure.js";
import type { NativeTaskTelemetry } from "./lia-task-telemetry.js";
import {
  LiaTaskRequestError,
  parseLiaTaskRequest,
} from "./lia-task-request.js";

const MAX_BODY_BYTES = 6 * 1024 * 1024;
const MAX_IN_FLIGHT = 8;
const BODY_TIMEOUT_MS = 2_000;
const RESPONSE_TIMEOUT_MS = 2_000;

function headersOf(request: IncomingMessage): Map<string, string> {
  const result = new Map<string, string>();
  for (let i = 0; i < request.rawHeaders.length; i += 2) {
    const name = request.rawHeaders[i]!.toLowerCase();
    if (result.has(name)) throw new Error("Invalid private headers");
    result.set(name, request.rawHeaders[i + 1]!);
  }
  return result;
}

function bodyOf(request: IncomingMessage): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let size = 0;
    const cleanup = () => {
      clearTimeout(timer);
      request.off("data", data);
      request.off("end", end);
      request.off("aborted", fail);
      request.off("error", fail);
    };
    const fail = () => {
      cleanup();
      request.pause();
      reject(new Error("Invalid private body"));
    };
    const data = (chunk: Buffer) => {
      size += chunk.length;
      if (size > MAX_BODY_BYTES) return fail();
      chunks.push(chunk);
    };
    const end = () => {
      cleanup();
      resolve(Buffer.concat(chunks, size));
    };
    const timer = setTimeout(fail, BODY_TIMEOUT_MS);
    timer.unref();
    request.on("data", data);
    request.once("end", end);
    request.once("aborted", fail);
    request.once("error", fail);
  });
}

function reply(
  response: ServerResponse,
  status: number,
  value: unknown,
  headers: Record<string, string> = {},
  close = false,
) {
  const body = JSON.stringify(value); // Construct before writing any headers.
  if (response.destroyed) return;
  const socket = response.socket;
  const timer = setTimeout(() => socket?.destroy(), RESPONSE_TIMEOUT_MS);
  timer.unref();
  response.once("close", () => clearTimeout(timer));
  response.once("finish", () => {
    clearTimeout(timer);
    if (close) socket?.destroy();
  });
  response.writeHead(status, {
    "Content-Type": "application/json",
    "Cache-Control": "private, no-store",
    "Content-Length": String(Buffer.byteLength(body)),
    ...(close ? { Connection: "close" } : {}),
    ...headers,
  });
  response.end(body);
}

function echo(
  claims: Pick<
    LiaTaskAssertionClaims,
    "request_id" | "operation_id" | "organization_public_id" | "project_id"
  >,
) {
  return {
    schema_version: 1,
    request_id: claims.request_id,
    operation_id: claims.operation_id,
    organization_public_id: claims.organization_public_id,
    project_id: claims.project_id,
  };
}

export function createLiaTaskHttpHandler(options: {
  verify: Awaited<ReturnType<typeof createTaskAssertionVerifier>>;
  execute: ReturnType<typeof createLiaTaskCoordinator>;
  trustCurrent?: () => boolean;
  telemetry?: NativeTaskTelemetry;
}) {
  const pending = new Set<Promise<void>>();
  let accepting = true;

  function diagnostic(failure: LiaTaskFailure, claims?: LiaTaskAssertionClaims) {
    try {
      options.telemetry?.event({ event: "lia.tasks.domain.failure", code: failure.code,
        ...(claims ? { operationId: claims.operation_id,
          ...options.telemetry.correlation({ traceparent: claims.traceparent, requestId: claims.request_id }) } : {}) });
    } catch { /* Logging cannot decide private admission or change a response. */ }
  }

  function refuse(request: IncomingMessage, response: ServerResponse) {
    // Unverified response correlation below is never admitted to general telemetry.
    diagnostic(new LiaTaskFailure("task_domain_unavailable"));
    // Never choose an authority from duplicate headers, even for correlation.
    let correlation;
    try {
      correlation = unverifiedTaskRefusalCorrelation(
        headersOf(request).get("x-lia-task-authority") ?? "",
        request.url ?? "",
      );
    } catch {
      /* generic refusal */
    }
    reply(
      response,
      503,
      {
        ...(correlation ? echo(correlation) : {}),
        error: new LiaTaskFailure("task_domain_unavailable").toJSON(),
      },
      {},
      true,
    );
  }

  async function run(request: IncomingMessage, response: ServerResponse) {
    let verified: Awaited<ReturnType<typeof options.verify>>;
    try {
      const headers = headersOf(request);
      const length = headers.get("content-length");
      if (
        request.method !== "POST" ||
        !liaTaskOperationForTarget(request.url ?? "") ||
        headers.has("authorization") ||
        headers.has("cookie") ||
        headers.has("expect") ||
        headers.has("content-encoding") ||
        (headers.has("transfer-encoding") &&
          headers.get("transfer-encoding") !== "chunked") ||
        (length !== undefined &&
          (!/^(0|[1-9][0-9]*)$/.test(length) ||
            Number(length) > MAX_BODY_BYTES)) ||
        !/^application\/json(?:;\s*charset=utf-8)?$/i.test(
          headers.get("content-type") ?? "",
        ) ||
        !(options.trustCurrent?.() ?? true)
      )
        throw new Error("Invalid private admission");
      const body = await bodyOf(request);
      verified = await options.verify({
        authority: headers.get("x-lia-task-authority") ?? "",
        method: request.method,
        requestTarget: request.url!,
        contentType: headers.get("content-type")!,
        traceparent: headers.get("traceparent"),
        body,
      });
    } catch {
      refuse(request, response);
      return;
    }
    let dispatched = false;
    const write = verified.claims.access === "write";
    try {
      const parsed = parseLiaTaskRequest(verified);
      verified.assertCurrent();
      dispatched = true;
      const result = await options.execute(parsed);
      const headers: Record<string, string> = {};
      if (write) {
        if (
          result.commandId !== verified.claims.command_id ||
          typeof result.replayed !== "boolean"
        )
          throw new Error("Invalid command reply");
        headers["X-Lia-Command-Id"] = result.commandId!;
        headers["Idempotency-Replayed"] = String(result.replayed);
      } else if (
        result.commandId !== undefined ||
        result.replayed !== undefined
      ) {
        throw new Error("Invalid read reply");
      }
      const expectedStatus =
        parsed.operationId === "lia_tasks_create_task_v1" ? 201 : 200;
      if (result.status !== expectedStatus)
        throw new Error("Invalid private reply status");
      reply(
        response,
        result.status,
        { ...echo(verified.claims), result: result.result },
        headers,
      );
    } catch (error) {
      const failure =
        error instanceof LiaTaskFailure
          ? error
          : !dispatched && error instanceof LiaTaskRequestError
            ? new LiaTaskFailure("invalid_request")
            : !dispatched && error instanceof LiaTaskAssertionError
              ? new LiaTaskFailure("task_domain_unavailable")
              : new LiaTaskFailure(
                  "task_internal_error",
                  dispatched && write ? "unknown" : "not_started",
                );
      diagnostic(failure, verified.claims);
      reply(response, failure.status, {
        ...echo(verified.claims),
        error: failure.toJSON(),
      });
    }
  }

  const handle: RequestListener = (request, response) => {
    if (!accepting || pending.size >= MAX_IN_FLIGHT) {
      refuse(request, response);
      return;
    }
    // The promise outlives a disconnected socket. Never release its slot on close.
    const execution = run(request, response).catch(() => {
      response.destroy();
    });
    pending.add(execution);
    void execution.finally(() => pending.delete(execution));
  };
  return {
    handle,
    stopAdmission: () => {
      accepting = false;
    },
    drain: async () => {
      accepting = false;
      await Promise.allSettled([...pending]);
    },
  };
}
