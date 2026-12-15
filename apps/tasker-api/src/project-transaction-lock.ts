import { sql } from "drizzle-orm";

import type { TaskerAuthorizationContext } from "./app.js";
import { resolveTaskerProjectAccess } from "./current-project-membership.js";
import type { TaskerDatabase } from "./database/session-store.js";

export type ProjectTransactionLockMode = "shared" | "exclusive";

type ProjectLockExecutor = Pick<TaskerDatabase, "execute">;

export const acquireProjectTransactionLocks = async (
  database: ProjectLockExecutor,
  projectInternalIds: readonly string[],
  mode: ProjectTransactionLockMode = "shared",
): Promise<void> => {
  const projectIds = [...new Set(projectInternalIds)].sort();
  for (const projectInternalId of projectIds) {
    if (mode === "exclusive") {
      // persistence-contract: raw-sql-ok - Move serializes both projects on the canonical Tasker lock key.
      await database.execute(
        sql`select pg_advisory_xact_lock(hashtextextended(${projectInternalId}::text, 5496996650311437125::bigint))`,
      );
    } else {
      // persistence-contract: raw-sql-ok - every normal Tasker writer shares the canonical project lock protocol.
      await database.execute(
        sql`select pg_advisory_xact_lock_shared(hashtextextended(${projectInternalId}::text, 5496996650311437125::bigint))`,
      );
    }
  }
};

export const withProjectTransaction = async <T>(
  database: TaskerDatabase,
  context: TaskerAuthorizationContext,
  access: "read" | "write",
  work: (
    transaction: TaskerDatabase,
    liveContext: TaskerAuthorizationContext,
  ) => Promise<T>,
): Promise<T> =>
  database.transaction(async (transaction) => {
    const scopedDatabase = transaction as unknown as TaskerDatabase;
    await acquireProjectTransactionLocks(
      scopedDatabase,
      [context.projectInternalId],
      "shared",
    );
    const liveContext = await resolveTaskerProjectAccess(
      scopedDatabase,
      context,
      { access, lockAuthorityRows: true },
    );
    return work(scopedDatabase, liveContext);
  });

export const withProjectWriteTransaction = async <T>(
  database: TaskerDatabase,
  context: TaskerAuthorizationContext,
  work: (
    transaction: TaskerDatabase,
    liveContext: TaskerAuthorizationContext,
  ) => Promise<T>,
): Promise<T> => withProjectTransaction(database, context, "write", work);
