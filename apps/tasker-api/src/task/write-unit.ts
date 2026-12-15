/** Internal task work inside a caller-owned, already-authorized transaction. */
import { PgTransaction } from "drizzle-orm/pg-core";
import { HTTPException } from "hono/http-exception";
import { z } from "zod";

import type { TaskerDatabase } from "../database/session-store.js";
import { TASK_PRIORITIES } from "./priority.js";
import type { TaskView } from "./routes.js";

export type TaskWriteTransaction = Parameters<
  Parameters<TaskerDatabase["transaction"]>[0]
>[0];

/** Data only. The outer owner publishes invalidation after a successful commit. */
export type TaskWriteResult = {
  task: TaskView;
  changed: boolean;
  activityIds: string[];
  notificationRecipientIds: string[];
  notificationCount: number;
};

// This is a domain input, not a second public DTO: the private boundary owns
// snake_case, strict civil dates, UUIDs, Unicode and request size validation.
// Legacy-compatible instants remain valid inside this engine.
const instant = z
  .string()
  .refine((value) => Number.isFinite(Date.parse(value)));
const patchSchema = z
  .object({
    title: z.string().optional(),
    description: z.string().optional(),
    status: z.string().min(1).optional(),
    priority: z.enum(TASK_PRIORITIES).optional(),
    userId: z.string().min(1).nullable().optional(),
    startDate: instant.nullable().optional(),
    dueDate: instant.nullable().optional(),
    position: z.number().int().min(0).max(2_147_483_647).optional(),
  })
  .strict()
  .refine(
    (value) =>
      Object.keys(value).length > 0 &&
      Object.values(value).every((item) => item !== undefined),
  );

export type TaskFieldPatch = Readonly<z.infer<typeof patchSchema>>;

export function snapshotTaskPatch(input: TaskFieldPatch): TaskFieldPatch {
  const parsed = patchSchema.safeParse(input);
  if (!parsed.success) {
    throw new HTTPException(400, { message: "Invalid task field patch" });
  }
  // All admitted values are primitives; no reference to caller input survives.
  return Object.freeze(parsed.data);
}

export function taskTransactionDatabase(
  transaction: TaskWriteTransaction,
): TaskerDatabase {
  if (!(transaction instanceof PgTransaction)) {
    throw new TypeError("Task write unit requires a caller-owned transaction");
  }
  // The engine's existing helpers use the common database query interface.
  // This cast does not open another transaction or assert current permission.
  return transaction as unknown as TaskerDatabase;
}
