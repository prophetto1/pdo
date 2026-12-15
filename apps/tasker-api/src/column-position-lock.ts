import { sql } from "drizzle-orm";

import type { TaskerDatabase } from "./database/session-store.js";

type ColumnPositionLockExecutor = Pick<TaskerDatabase, "execute">;

const COLUMN_POSITION_LOCK_NAMESPACE = "lia-tasker-column-position";

export const acquireColumnPositionAllocationLock = async (
  database: ColumnPositionLockExecutor,
  projectInternalId: string,
): Promise<void> => {
  const lockKey = `${COLUMN_POSITION_LOCK_NAMESPACE}:${projectInternalId}`;
  // persistence-contract: raw-sql-ok - this transaction lock serializes column creation with full-permutation reorder.
  await database.execute(
    sql`select pg_advisory_xact_lock(hashtextextended(${lockKey}, 0))`,
  );
};
