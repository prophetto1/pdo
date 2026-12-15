import { asc, eq } from "drizzle-orm";

import { acquireColumnPositionAllocationLock } from "./column-position-lock.js";
import { lockTarget } from "./database/lock-target.js";
import type { TaskerDatabase } from "./database/session-store.js";
import { columnTable } from "./database/schema.js";

export const DEFAULT_PROJECT_COLUMNS = [
  { name: "To Do", slug: "to-do", isFinal: false },
  { name: "In Progress", slug: "in-progress", isFinal: false },
  { name: "In Review", slug: "in-review", isFinal: false },
  { name: "Done", slug: "done", isFinal: true },
] as const;

/**
 * Provision missing default workflow columns without racing a user-created
 * column or a full reorder. The caller already holds the canonical shared
 * project lock; this narrower lock serializes every position allocator.
 */
export async function ensureDefaultProjectColumns(
  database: TaskerDatabase,
  projectInternalId: string,
  beforeWrite: () => void = () => {},
): Promise<void> {
  await acquireColumnPositionAllocationLock(database, projectInternalId);
  const existing = await database
    .select({ slug: columnTable.slug, position: columnTable.position })
    .from(columnTable)
    .where(eq(columnTable.projectId, projectInternalId))
    .orderBy(asc(columnTable.position))
    .for("update", { of: lockTarget(columnTable) });
  const existingSlugs = new Set(existing.map(({ slug }) => slug));
  let nextPosition =
    existing.reduce(
      (maximum, { position }) => Math.max(maximum, position),
      -1,
    ) + 1;
  const missing = DEFAULT_PROJECT_COLUMNS.filter(
    ({ slug }) => !existingSlugs.has(slug),
  ).map((column) => ({
    projectId: projectInternalId,
    ...column,
    position: nextPosition++,
  }));
  if (missing.length === 0) return;

  beforeWrite();
  await database
    .insert(columnTable)
    .values(missing)
    .onConflictDoNothing({ target: [columnTable.projectId, columnTable.slug] });
}
