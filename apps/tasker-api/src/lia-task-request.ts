/** Typed phase of the private protocol. Parsing is not database authorization. */
import { createHash } from "node:crypto";
import { z } from "zod";

import type {
  LiaTaskAssertionClaims,
  VerifiedTaskAssertion,
} from "./lia-task-authority.js";

const MAX_BODY_BYTES = 6 * 1024 * 1024;
const uuid = z
  .string()
  .regex(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
const commandId = z
  .string()
  .regex(
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
  );
const priority = z.enum(["no-priority", "low", "medium", "high", "urgent"]);
const status = z.string().min(1);
const page = z.number().int().min(1).max(Number.MAX_SAFE_INTEGER);
const limit = z.number().int().min(1).max(100);
const civilDate = z
  .string()
  .regex(/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/)
  .refine((value) => {
    const [year, month, day] = value.split("-").map(Number);
    if (year! < 1 || month! < 1 || month! > 12 || day! < 1) return false;
    const leap = year! % 4 === 0 && (year! % 100 !== 0 || year! % 400 === 0);
    const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    return day! <= days[month! - 1]!;
  });
const activityQuery = z
  .object({ page: page.default(1), limit: limit.default(50) })
  .strict();
const boardQuery = activityQuery
  .extend({
    status: status.optional(),
    priority: priority.optional(),
    assignee_id: uuid.optional(),
    due_after: civilDate.optional(),
    due_before: civilDate.optional(),
    include_description: z.boolean().default(false),
    sort_by: z
      .enum([
        "created_at",
        "priority",
        "due_date",
        "position",
        "title",
        "number",
      ])
      .default("position"),
    sort_order: z.enum(["asc", "desc"]).default("asc"),
  })
  .refine(
    (value) =>
      value.due_after === undefined ||
      value.due_before === undefined ||
      value.due_after <= value.due_before,
  );
const createPayload = z
  .object({
    title: z.string(),
    description: z.string().default(""),
    status: status.default("to-do"),
    priority: priority.default("no-priority"),
    assignee_id: uuid.nullable().default(null),
    start_date: civilDate.nullable().default(null),
    due_date: civilDate.nullable().default(null),
  })
  .strict();
const patchPayload = z
  .object({
    title: z.string().optional(),
    description: z.string().optional(),
    status: status.optional(),
    priority: priority.optional(),
    assignee_id: uuid.nullable().optional(),
    start_date: civilDate.nullable().optional(),
    due_date: civilDate.nullable().optional(),
    position: z
      .number()
      .int()
      .min(0)
      .max(2_147_483_647)
      .transform((value) => (value === 0 ? 0 : value))
      .optional(),
  })
  .strict()
  .refine((value) => Object.keys(value).length > 0);
const body = z.object({ schema_version: z.literal(1) }).strict();
const schemas = {
  lia_tasks_read_board_v1: body.extend({ query: boardQuery }),
  lia_tasks_read_task_v1: body.extend({ task_id: uuid }),
  lia_tasks_create_task_v1: body.extend({
    command_id: commandId,
    payload: createPayload,
  }),
  lia_tasks_patch_task_v1: body.extend({
    command_id: commandId,
    task_id: uuid,
    payload: patchPayload,
  }),
  lia_tasks_read_activity_v1: body.extend({
    task_id: uuid,
    query: activityQuery,
  }),
  lia_tasks_read_command_v1: body.extend({ command_id: commandId }),
} as const;

type Operation = keyof typeof schemas;
type TaskOperationAuthority = Pick<LiaTaskAssertionClaims,
  "access" | "command_id" | "credential_id" | "credential_kind" | "exp" |
  "operation_id" | "organization_id" | "organization_public_id" | "project_id" |
  "project_internal_id" | "request_id" | "sub" | "traceparent"
>;
type DeepReadonly<T> = T extends object
  ? { readonly [K in keyof T]: DeepReadonly<T[K]> }
  : T;
type ParsedOperation<K extends Operation> = {
  readonly operationId: K;
  readonly body: DeepReadonly<z.output<(typeof schemas)[K]>>;
  readonly authority: TaskOperationAuthority;
  /** Freshness only. The handler must also check current locked DB authority. */
  readonly assertCurrent: () => void;
  readonly logicalRequestSha256: K extends
    "lia_tasks_create_task_v1" | "lia_tasks_patch_task_v1"
    ? string
    : null;
};
export type LiaTaskRequest = {
  [K in Operation]: ParsedOperation<K>;
}[Operation];
export type LiaTaskCommand = Extract<
  LiaTaskRequest,
  { operationId: "lia_tasks_create_task_v1" | "lia_tasks_patch_task_v1" }
>;

export class LiaTaskRequestError extends Error {
  constructor() {
    super("Invalid private task request");
    this.name = "LiaTaskRequestError";
  }
}

function requireValue(condition: unknown): asserts condition {
  if (!condition) throw new LiaTaskRequestError();
}

function validText(text: string): boolean {
  return (
    !text.includes("\0") && Buffer.from(text, "utf8").toString("utf8") === text
  );
}

function parseBody(text: string): unknown {
  requireValue(Buffer.byteLength(text, "utf8") <= MAX_BODY_BYTES);
  // Native JSON.parse owns grammar, including escape syntax and trailing text.
  // A second bounded walk retains names/numeric spellings that JSON.parse loses.
  const decoded: unknown = JSON.parse(text);
  requireValue(
    decoded !== null && typeof decoded === "object" && !Array.isArray(decoded),
  );
  const frames: Array<{ keys: Set<string>; expectingKey: boolean }> = [];
  const tokens = /"(?:\\.|[^"\\])*"|[{}\[\],:]|[^\s{}\[\],:"]+/g;
  for (const match of text.matchAll(tokens)) {
    const token = match[0];
    if (token === "{") {
      frames.push({ keys: new Set(), expectingKey: true });
      requireValue(frames.length <= 2);
    } else if (token === "}") {
      frames.pop();
    } else if (token === "[" || token === "]") {
      throw new LiaTaskRequestError();
    } else if (token === ",") {
      frames.at(-1)!.expectingKey = true;
    } else if (token === ":") {
      frames.at(-1)!.expectingKey = false;
    } else if (token.startsWith('"')) {
      const value: string = JSON.parse(token);
      requireValue(validText(value));
      const frame = frames.at(-1)!;
      if (frame.expectingKey) {
        requireValue(!frame.keys.has(value));
        frame.keys.add(value);
      }
    } else if (!["true", "false", "null"].includes(token)) {
      requireValue(
        /^-?(0|[1-9][0-9]*)$/.test(token) &&
          Number.isSafeInteger(Number(token)),
      );
    }
  }
  return decoded;
}

function freeze<T>(value: T): DeepReadonly<T> {
  if (value !== null && typeof value === "object") {
    for (const item of Object.values(value)) freeze(item);
    Object.freeze(value);
  }
  return value as DeepReadonly<T>;
}

// Used only for the fixed ASCII-keyed command document below. Public payload
// validation has already excluded floats, arrays, undefined and arbitrary keys.
function canonical(value: unknown): string {
  if (value !== null && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${canonical(record[key])}`)
      .join(",")}}`;
  }
  return JSON.stringify(value);
}

export function parseLiaTaskRequest(
  verified: Omit<VerifiedTaskAssertion, "claims"> & { claims: TaskOperationAuthority },
): LiaTaskRequest {
  // Preserve the safe assertion error category when the request expired since verification.
  verified.assertCurrent();
  try {
    requireValue(
      validText(verified.claims.organization_public_id) &&
        validText(verified.claims.project_id),
    );
    const operationId = verified.claims.operation_id;
    const schema = schemas[operationId];
    requireValue(schema);
    const parsed = schema.parse(parseBody(verified.bodyText));
    const write =
      operationId === "lia_tasks_create_task_v1" ||
      operationId === "lia_tasks_patch_task_v1";
    let logicalRequestSha256: string | null = null;
    if (write) {
      requireValue("command_id" in parsed && "payload" in parsed);
      requireValue(
        parsed.command_id === verified.claims.command_id &&
          verified.claims.access === "write",
      );
      const logical = {
        version: 1,
        operation_id: operationId,
        organization_id: verified.claims.organization_id,
        project_id: verified.claims.project_internal_id,
        task_id: "task_id" in parsed ? parsed.task_id : null,
        payload: parsed.payload,
      };
      logicalRequestSha256 = createHash("sha256")
        .update(canonical(logical), "utf8")
        .digest("hex");
    } else {
      requireValue(
        verified.claims.command_id === undefined &&
          verified.claims.access === "read",
      );
    }
    const request = {
      operationId,
      body: freeze(parsed),
      authority: Object.freeze({ ...verified.claims }),
      assertCurrent: verified.assertCurrent.bind(verified),
      logicalRequestSha256,
    };
    // The selected schema above establishes the operation/body relationship.
    return Object.freeze(request) as LiaTaskRequest;
  } catch {
    // Zod and JSON parser diagnostics may contain rejected content. Do not return them.
    throw new LiaTaskRequestError();
  }
}
