import { getTableName } from "drizzle-orm";
import { alias, type PgTable } from "drizzle-orm/pg-core";

/** PostgreSQL's FOR ... OF takes an unqualified relation name or query alias.
 * Use only in the OF list; keep the original table in FROM/JOIN expressions. */
export const lockTarget = <TTable extends PgTable>(table: TTable) =>
  alias(table, getTableName(table));
