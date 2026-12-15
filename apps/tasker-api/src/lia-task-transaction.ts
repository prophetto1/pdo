/** Bounded, single-connection transaction ownership for the private task lane. */
import { performance } from "node:perf_hooks";
import { sql } from "drizzle-orm";
import { drizzle } from "drizzle-orm/node-postgres";
import { HTTPException } from "hono/http-exception";
import { types as pgTypes, type Client, type PoolClient } from "pg";

import { postgresErrorCode } from "./database/postgres-error.js";
import * as schema from "./database/schema.js";
import type { TaskerDatabase } from "./database/session-store.js";
import { LiaTaskAssertionError } from "./lia-task-authority.js";
import { LiaTaskFailure } from "./lia-task-failure.js";
import type { LiaTaskRequest } from "./lia-task-request.js";
import {
  taskTransactionDatabase,
  type TaskWriteTransaction,
} from "./task/write-unit.js";

export type LiaTaskConnectionFactory = () => Promise<PoolClient>;
export type LiaTaskTransaction = {
  transaction: TaskWriteTransaction;
  database: TaskerDatabase;
  guard: () => void;
  beforeWrite: () => void;
};

class Deadline extends Error {
  constructor() {
    super("Private task deadline exceeded");
  }
}

function closeBrokenClient(client: PoolClient) {
  // PoolClient inherits Client at runtime; its typings omit end to encourage
  // ordinary release. This fallback is only for a throwing pool release hook.
  try {
    void (client as unknown as Client).end().catch(() => {});
  } catch {
    /* no unsafe reuse */
  }
}

function safeFailure(
  error: unknown,
  rolledBack: boolean,
  write: boolean,
): LiaTaskFailure {
  const outcome = rolledBack ? "rolled_back" : "not_started";
  if (error instanceof LiaTaskFailure) {
    return error.outcome === "committed"
      ? error
      : new LiaTaskFailure(error.code, outcome);
  }
  if (error instanceof LiaTaskAssertionError)
    return new LiaTaskFailure("task_domain_unavailable", outcome);
  // Late assignee/recipient helper calls run inside the domain unit. Classify
  // availability only when the failed parameterized query names an owned helper.
  if (
    ["42883", "42501", "3F000", "42P01"].includes(
      postgresErrorCode(error) ?? "",
    )
  ) {
    let item = error;
    for (
      let depth = 0;
      depth < 8 && item !== null && typeof item === "object";
      depth++
    ) {
      const candidate = item as { query?: unknown; cause?: unknown };
      if (
        typeof candidate.query === "string" &&
        /tasker_authority\.(?:resolve_project_access_v1|check_credential_v1|resolve_assignee_v1|resolve_notification_recipients_v1)\s*\(/.test(
          candidate.query,
        )
      )
        return new LiaTaskFailure("task_domain_unavailable", outcome);
      item = candidate.cause;
    }
  }
  if (
    error instanceof Deadline ||
    ["57014", "25P04"].includes(postgresErrorCode(error) ?? "")
  )
    return new LiaTaskFailure(
      write
        ? rolledBack
          ? "command_busy"
          : "task_domain_unavailable"
        : "task_domain_timeout",
      outcome,
    );
  if (error instanceof HTTPException) {
    if (error.status === 404)
      return new LiaTaskFailure("resource_not_found", outcome);
    if (error.status === 400) {
      const code = error.message.startsWith("Invalid task status:")
        ? "invalid_status"
        : error.message ===
            "Task assignee is not an active member of this Lia project"
          ? "invalid_assignee"
          : "task_internal_error";
      return new LiaTaskFailure(code, outcome);
    }
  }
  return new LiaTaskFailure(
    rolledBack ? "task_internal_error" : "task_domain_unavailable",
    outcome,
  );
}

/** No retries and no effects. A successful return means COMMIT was acknowledged. */
export async function runLiaTaskTransaction<T>(
  connect: LiaTaskConnectionFactory,
  request: LiaTaskRequest,
  work: (scope: LiaTaskTransaction) => Promise<T>,
): Promise<T> {
  const started = performance.now();
  const expiresAt = (request.authority.exp + 2) * 1000;
  const budget = Math.min(6000, expiresAt - Date.now());
  const write = request.authority.access === "write";
  let cancelled = false,
    timedOut = false,
    began = false,
    completedBody = false,
    attemptedWrite = false;
  let acknowledged = false,
    released = false;
  let commitInFlight = false,
    connectionFailed = false;
  let commitRolledBack = false;
  let pendingClientError: Error | undefined;
  let bodyFailure: unknown;
  let committedResult: T;
  let client: PoolClient | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let rejectClientError: (error: unknown) => void = () => {};
  const clientFailure = new Promise<never>((_, reject) => {
    rejectClientError = reject;
  });
  // This handler remains through destruction until the client's end event.
  const onClientError = (error: Error) => {
    cancelled = true;
    connectionFailed = true;
    if (acknowledged) return;
    // The COMMIT query reply outranks a subsequent socket error. Its promise
    // is still bounded by the total deadline if the driver cannot settle it.
    if (commitInFlight) {
      pendingClientError = error;
      return;
    }
    rejectClientError(error);
  };
  const remaining = () =>
    Math.floor(
      Math.min(budget - (performance.now() - started), expiresAt - Date.now()),
    );
  const guard = () => {
    request.assertCurrent();
    if (cancelled || remaining() <= 0) throw new Deadline();
  };
  const release = (destroy: boolean) => {
    if (!client || released) return;
    released = true;
    const borrowed = client;
    const remove = () => borrowed.removeListener("error", onClientError);
    if (destroy) borrowed.once("end", remove);
    try {
      borrowed.release(destroy);
    } catch {
      // Even a broken pool callback must not replace an acknowledged result.
      closeBrokenClient(borrowed);
    }
    if (!destroy) remove();
  };
  try {
    guard();
  } catch (error) {
    throw safeFailure(error, false, write);
  }

  const deadline = new Promise<never>((_, reject) => {
    timer = setTimeout(
      () => {
        cancelled = true;
        timedOut = true;
        release(true);
        reject(new Deadline());
      },
      Math.max(1, remaining()),
    );
  });

  const execute = async () => {
    let acquisitionEnded = false;
    let acquisitionTimer: ReturnType<typeof setTimeout> | undefined;
    try {
      client = await Promise.race([
        Promise.resolve()
          .then(connect)
          .then((borrowed) => {
            if (acquisitionEnded || cancelled) {
              try {
                borrowed.release();
              } catch {
                closeBrokenClient(borrowed);
              }
              throw new Deadline();
            }
            return borrowed;
          }),
        new Promise<never>((_, reject) => {
          acquisitionTimer = setTimeout(
            () => {
              acquisitionEnded = true;
              reject(new LiaTaskFailure("task_domain_unavailable"));
            },
            Math.max(1, Math.min(1000, remaining())),
          );
        }),
      ]);
    } finally {
      acquisitionEnded = true;
      if (acquisitionTimer) clearTimeout(acquisitionTimer);
    }
    client.on("error", onClientError);
    guard();
    const borrowed = client;
    const query = (...args: unknown[]): Promise<unknown> => {
      const config = args[0];
      const text =
        typeof config === "string"
          ? config
          : config && typeof config === "object" && "text" in config
            ? config.text
            : null;
      const commit = text === "commit";
      if (commit) commitInFlight = true;
      // Drizzle's text decoder feeds TIMESTAMPTZ to new Date(), which changes
      // years00–99 and rejects historical zone offsets containing seconds.
      // Use the installed PostgreSQL parser on this native connection only.
      // Drizzle's timestamp column accepts the resulting Date without reparsing.
      let driverArgs = args;
      if (config && typeof config === "object" && "types" in config) {
        const configured = config.types as
          | {
              getTypeParser?: (
                oid: number,
                format?: "text" | "binary",
              ) => unknown;
            }
          | undefined;
        if (typeof configured?.getTypeParser === "function") {
          const getTypeParser = configured.getTypeParser.bind(configured);
          driverArgs = [
            {
              ...config,
              types: {
                ...configured,
                getTypeParser: (oid: number, format?: "text" | "binary") =>
                  oid === pgTypes.builtins.TIMESTAMPTZ &&
                  (format === undefined || format === "text")
                    ? pgTypes.getTypeParser(oid, "text")
                    : getTypeParser(oid, format),
              },
            },
            ...args.slice(1),
          ];
        }
      }
      const invoke = borrowed.query as unknown as (
        ...args: unknown[]
      ) => Promise<unknown>;
      return Promise.resolve()
        .then(() => invoke.apply(borrowed, driverArgs))
        .then(
          (result) => {
            if (commit) {
              commitInFlight = false;
              const tag =
                result && typeof result === "object" && "command" in result
                  ? result.command
                  : null;
              if (tag !== "COMMIT") {
                commitRolledBack = tag === "ROLLBACK";
                throw new Error("Private task COMMIT was not acknowledged");
              }
              acknowledged = true;
              commitInFlight = false;
            }
            return result;
          },
          (error) => {
            if (commit) {
              commitInFlight = false;
              if (pendingClientError) rejectClientError(pendingClientError);
            }
            throw error;
          },
        );
    };
    // Observe the COMMIT query reply before the outer ORM continuation. Every
    // other method keeps the checked-out client as its original receiver.
    const observed = new Proxy(borrowed, {
      get(target, name) {
        if (name === "query") return query;
        const value = Reflect.get(target, name, target);
        return typeof value === "function" ? value.bind(target) : value;
      },
    });
    const database = drizzle(observed, { schema });
    // Drizzle's BEGIN is outside its internal try/finally; our outer owner
    // releases this checked-out client even if that first query fails.
    const result = await database.transaction(async (transaction) => {
      began = true;
      try {
        guard();
        const ms = remaining();
        if (ms <= 0) throw new Deadline();
        // PG17 total transaction timeout bounds every later statement too.
        // persistence-contract: raw-sql-ok - transaction-local bounded deadlines, no session-wide configuration.
        await transaction.execute(sql`select
          set_config('transaction_timeout', ${String(ms)}::text, true),
          set_config('statement_timeout', ${String(ms)}::text, true),
          set_config('lock_timeout', ${String(Math.min(2000, ms))}::text, true)`);
        const result = await work({
          transaction,
          database: taskTransactionDatabase(transaction),
          guard,
          beforeWrite: () => {
            guard();
            attemptedWrite = true;
          },
        });
        guard();
        completedBody = true;
        committedResult = result;
        return result;
      } catch (error) {
        bodyFailure = error;
        throw error;
      }
    });
    return result;
  };

  try {
    return await Promise.race([execute(), deadline, clientFailure]);
  } catch (error) {
    if (acknowledged) return committedResult!;
    cancelled = true;
    if (commitRolledBack)
      throw new LiaTaskFailure("task_internal_error", "rolled_back");
    // A later successful ROLLBACK cannot disprove a COMMIT whose reply was lost.
    if (write && completedBody)
      throw new LiaTaskFailure("command_outcome_unknown", "unknown");
    if (
      bodyFailure instanceof LiaTaskFailure &&
      bodyFailure.outcome === "committed"
    )
      throw bodyFailure;
    const abortCode = postgresErrorCode(bodyFailure);
    if (["40001", "40P01", "55P03"].includes(abortCode ?? ""))
      throw new LiaTaskFailure("command_busy", "rolled_back");
    const rolledBack =
      began && bodyFailure !== undefined && error === bodyFailure;
    if (write && attemptedWrite && !rolledBack)
      throw new LiaTaskFailure("command_outcome_unknown", "unknown");
    throw safeFailure(
      bodyFailure ?? (timedOut ? new Deadline() : error),
      rolledBack,
      write,
    );
  } finally {
    if (timer) clearTimeout(timer);
    // Destroy all failed connections, including a failed/uncertain BEGIN.
    release(!acknowledged || connectionFailed);
  }
}
