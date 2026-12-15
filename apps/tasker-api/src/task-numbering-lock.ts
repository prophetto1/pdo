import { sql } from "drizzle-orm";

import type { TaskerDatabase } from "./database/session-store.js";

type TaskNumberLockExecutor = Pick<TaskerDatabase, "execute">;

const TASK_NUMBER_LOCK_NAMESPACE = "lia-tasker-number";

export const acquireTaskNumberAllocationLock = async (
  database: TaskNumberLockExecutor,
  projectInternalId: string,
): Promise<void> => {
  const lockKey = `${TASK_NUMBER_LOCK_NAMESPACE}:${projectInternalId}`;
  // persistence-contract: raw-sql-ok - a Postgres transaction advisory lock serializes every Tasker number allocation path.
  await database.execute(
    sql`select pg_advisory_xact_lock(hashtextextended(${lockKey}, 0))`,
  );
};
