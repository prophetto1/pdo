/** Persistence only: callers own live authority, task scope and outer commit. */
import { and, eq, ne, sql } from "drizzle-orm";
import { z } from "zod";

import {
  validateLiaTaskDetail,
  type LiaTaskDetail,
} from "../lia-task-detail.js";
import {
  taskTransactionDatabase,
  type TaskWriteTransaction,
} from "../task/write-unit.js";
import { commandReceiptTable as receipts } from "./schema.js";

const uuid = z
  .string()
  .regex(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
const commandId = z
  .string()
  .regex(
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
  );
const keySchema = z
  .object({ projectId: uuid, actorUserId: uuid, commandId })
  .strict();
const fields = {
  operationId: z.enum(["lia_tasks_create_task_v1", "lia_tasks_patch_task_v1"]),
  requestSha256: z.string().regex(/^[0-9a-f]{64}$/),
  targetTaskId: uuid,
  credentialKind: z.enum(["user_session", "user_api_key"]),
  credentialId: uuid,
  initialRequestId: uuid,
  httpStatus: z.union([z.literal(200), z.literal(201)]),
  activityIds: z.array(uuid),
};
const insertSchema = z
  .object(fields)
  .strict()
  .refine(
    (value) =>
      value.httpStatus ===
      (value.operationId === "lia_tasks_create_task_v1" ? 201 : 200),
  );
const recordSchema = keySchema
  .extend({
    ...fields,
    committedAt: z.date(),
    responseExpiresAt: z.date(),
    schemaVersion: z.literal(1),
    responseJson: z.unknown(),
  })
  .strict();

export type TaskCommandKey = Readonly<z.infer<typeof keySchema>>;
export type NewTaskCommandReceipt = Readonly<
  Omit<z.infer<typeof insertSchema>, "activityIds">
> & {
  readonly activityIds: readonly string[];
  readonly response: LiaTaskDetail;
};
export type TaskCommandReceipt = TaskCommandKey &
  Readonly<Omit<z.infer<typeof insertSchema>, "activityIds">> & {
    readonly committedAt: string;
    readonly responseExpiresAt: string;
    readonly responseExpired: boolean;
    readonly response: LiaTaskDetail | null;
    readonly activityIds: readonly string[];
    readonly schemaVersion: 1;
  };

export class TaskCommandReceiptError extends Error {
  constructor() {
    super("Invalid task command receipt");
    this.name = "TaskCommandReceiptError";
  }
}

function keySnapshot(key: TaskCommandKey): TaskCommandKey {
  const parsed = keySchema.safeParse(key);
  if (!parsed.success) throw new TaskCommandReceiptError();
  return Object.freeze(parsed.data);
}

function keyFilter(key: TaskCommandKey) {
  return and(
    eq(receipts.projectId, key.projectId),
    eq(receipts.actorUserId, key.actorUserId),
    eq(receipts.commandId, key.commandId),
  );
}

/** Call only after project + actor + credential locks, before the receipt/task. */
export async function acquireTaskCommandLock(
  transaction: TaskWriteTransaction,
  input: TaskCommandKey,
): Promise<void> {
  const database = taskTransactionDatabase(transaction);
  const key = keySnapshot(input);
  const name =
    "lia-tasker-command-v1:" +
    [key.projectId, key.actorUserId, key.commandId]
      .map((value) => `${value.length}:${value}`)
      .join("");
  // persistence-contract: raw-sql-ok - distinct, length-delimited command namespace on the canonical advisory seed.
  await database.execute(
    sql`select pg_advisory_xact_lock(hashtextextended(${name}::text, 5496996650311437125::bigint))`,
  );
}

export async function readTaskCommandReceipt(
  transaction: TaskWriteTransaction,
  input: TaskCommandKey,
  projectPublicId: string,
  lockRow = false,
): Promise<TaskCommandReceipt | null> {
  const database = taskTransactionDatabase(transaction);
  const key = keySnapshot(input);
  const query = database.select().from(receipts).where(keyFilter(key)).limit(1);
  const [raw] = lockRow ? await query.for("update") : await query;
  if (!raw) return null;
  // This separate query is intentional: a SELECT projection may be evaluated
  // before its row lock is acquired. Expiry must use the time after that wait.
  const clock = await database.execute<{ nowMs: number }>(
    sql`select (extract(epoch from clock_timestamp()) * 1000)::double precision as "nowMs"`,
  );
  try {
    const row = recordSchema.parse(raw);
    const nowMs = z.number().finite().parse(clock.rows[0]?.nowMs);
    if (
      row.projectId !== key.projectId ||
      row.actorUserId !== key.actorUserId ||
      row.commandId !== key.commandId ||
      row.httpStatus !==
        (row.operationId === "lia_tasks_create_task_v1" ? 201 : 200) ||
      row.responseExpiresAt.getTime() - row.committedAt.getTime() !==
        168 * 3600 * 1000
    )
      throw new TaskCommandReceiptError();
    const response =
      row.responseJson === null
        ? null
        : validateLiaTaskDetail(row.responseJson, {
            taskId: row.targetTaskId,
            projectPublicId,
          });
    const expired =
      response === null || row.responseExpiresAt.getTime() <= nowMs;
    const {
      responseJson: _json,
      committedAt,
      responseExpiresAt,
      ...rest
    } = row;
    return Object.freeze({
      ...rest,
      activityIds: Object.freeze([...row.activityIds]),
      committedAt: committedAt.toISOString(),
      responseExpiresAt: responseExpiresAt.toISOString(),
      response: expired ? null : response,
      responseExpired: expired,
    });
  } catch {
    throw new TaskCommandReceiptError();
  }
}

/** Existence only; the later read handler conceals another actor's command. */
export async function otherActorHasTaskCommand(
  transaction: TaskWriteTransaction,
  input: TaskCommandKey,
): Promise<boolean> {
  const database = taskTransactionDatabase(transaction);
  const key = keySnapshot(input);
  const rows = await database
    .select({ present: sql<boolean>`true` })
    .from(receipts)
    .where(
      and(
        eq(receipts.projectId, key.projectId),
        eq(receipts.commandId, key.commandId),
        ne(receipts.actorUserId, key.actorUserId),
      ),
    )
    .limit(1);
  return rows.length > 0;
}

/** No upsert: collision is an error; only the coordinator decides replay. */
export async function insertTaskCommandReceipt(
  transaction: TaskWriteTransaction,
  input: TaskCommandKey,
  projectPublicId: string,
  value: NewTaskCommandReceipt,
): Promise<TaskCommandReceipt> {
  const database = taskTransactionDatabase(transaction);
  const key = keySnapshot(input);
  let fields: z.infer<typeof insertSchema>;
  let response: LiaTaskDetail;
  try {
    const { response: candidate, ...rest } = value;
    fields = insertSchema.parse(rest);
    response = validateLiaTaskDetail(candidate, {
      taskId: fields.targetTaskId,
      projectPublicId,
    });
  } catch {
    throw new TaskCommandReceiptError();
  }
  // Snapshot JSON and activities before the first await. Never retain caller
  // objects or compute the two retention timestamps with separate clock calls.
  const body = JSON.stringify(response);
  const activities = fields.activityIds.map((id) => sql`${id}::uuid`);
  // persistence-contract: raw-sql-ok - atomic receipt insert with one database clock and parameterized validated data.
  await database.execute(sql`
    with receipt_time as materialized (select date_trunc('milliseconds', clock_timestamp()) as at)
    insert into tasker.command_receipt (
      project_id, actor_user_id, command_id, operation_id, request_sha256, target_task_id,
      credential_kind, credential_id, initial_request_id, committed_at, http_status,
      response_json, response_expires_at, activity_ids, schema_version
    ) select ${key.projectId}::uuid, ${key.actorUserId}::uuid, ${key.commandId}::uuid,
      ${fields.operationId}, ${fields.requestSha256}, ${fields.targetTaskId}::uuid,
      ${fields.credentialKind}, ${fields.credentialId}::uuid, ${fields.initialRequestId}::uuid,
      at, ${fields.httpStatus}::smallint, ${body}::jsonb, at + interval '168 hours',
      ARRAY[${sql.join(activities, sql`, `)}]::uuid[], 1 from receipt_time
  `);
  const receipt = await readTaskCommandReceipt(
    transaction,
    key,
    projectPublicId,
    true,
  );
  if (!receipt) throw new TaskCommandReceiptError();
  return receipt;
}

/** Maintenance only. Clears cached content, never durable command identity. */
export async function clearExpiredTaskCommandResponses(
  transaction: TaskWriteTransaction,
  limit = 100,
): Promise<number> {
  const database = taskTransactionDatabase(transaction);
  if (!Number.isInteger(limit) || limit < 1 || limit > 1000)
    throw new TaskCommandReceiptError();
  // A stable statement cutoff permits an index range condition; a volatile
  // per-row clock would scan live cache entries even when none has expired.
  // persistence-contract: raw-sql-ok - bounded skip-locked cache cleanup, retaining the entire permanent tombstone.
  const result = await database.execute(sql`
    with expired as materialized (
      select project_id, actor_user_id, command_id from tasker.command_receipt
      where response_json is not null and response_expires_at <= statement_timestamp()
      order by response_expires_at, project_id, actor_user_id, command_id
      limit ${limit} for update skip locked
    ) update tasker.command_receipt as receipt set response_json = null from expired
    where receipt.project_id = expired.project_id and receipt.actor_user_id = expired.actor_user_id
      and receipt.command_id = expired.command_id
      and receipt.response_json is not null and receipt.response_expires_at <= statement_timestamp()
    returning 1
  `);
  return result.rows.length;
}
