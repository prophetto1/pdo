import { and, asc, eq, sql } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { acquireColumnPositionAllocationLock } from "../column-position-lock.js";
import { resolveTaskerProjectAccess } from "../current-project-membership.js";
import { postgresErrorMetadata } from "../database/postgres-error.js";
import { lockTarget } from "../database/lock-target.js";
import type { TaskerDatabase } from "../database/session-store.js";
import { columnTable, taskTable } from "../database/schema.js";
import {
  withProjectTransaction,
  withProjectWriteTransaction,
} from "../project-transaction-lock.js";
import type {
  ColumnView,
  CreateColumnInput,
  UpdateColumnInput,
} from "./routes.js";

const VIRTUAL_STATUSES = ["planned", "archived"] as const;
const COLUMN_SLUG_UNIQUE_CONSTRAINT = "tasker_column_project_slug_unique";

const isColumnSlugConflict = (error: unknown): boolean => {
  const metadata = postgresErrorMetadata(error);
  return (
    metadata?.code === "23505" &&
    metadata.constraint === COLUMN_SLUG_UNIQUE_CONSTRAINT
  );
};

const toSlug = (name: string): string =>
  name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");

const selectedColumnFields = {
  id: columnTable.id,
  projectId: columnTable.projectId,
  name: columnTable.name,
  slug: columnTable.slug,
  position: columnTable.position,
  icon: columnTable.icon,
  color: columnTable.color,
  isFinal: columnTable.isFinal,
  createdAt: columnTable.createdAt,
  updatedAt: columnTable.updatedAt,
};

type SelectedColumn = {
  id: string;
  projectId: string;
  name: string;
  slug: string;
  position: number;
  icon: string | null;
  color: string | null;
  isFinal: boolean;
  createdAt: Date;
  updatedAt: Date;
};

const columnView = (
  column: SelectedColumn,
  context: TaskerAuthorizationContext,
): ColumnView => ({
  ...column,
  projectId: context.projectPublicId,
  createdAt: column.createdAt.toISOString(),
  updatedAt: column.updatedAt.toISOString(),
});

export class DrizzleColumnService {
  constructor(
    private readonly database: TaskerDatabase,
    private readonly moveEnabled = false,
  ) {}

  private async listColumnsFromDatabase(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
  ): Promise<ColumnView[]> {
    const columns = await database
      .select(selectedColumnFields)
      .from(columnTable)
      .where(eq(columnTable.projectId, context.projectInternalId))
      .orderBy(asc(columnTable.position));
    return columns.map((column) => columnView(column, context));
  }

  async listColumns(
    context: TaskerAuthorizationContext,
    requestedProjectPublicId = context.projectPublicId,
  ): Promise<ColumnView[]> {
    if (requestedProjectPublicId === context.projectPublicId) {
      return withProjectTransaction(
        this.database,
        context,
        "read",
        (database, liveContext) =>
          this.listColumnsFromDatabase(database, liveContext),
      );
    }
    if (!this.moveEnabled) {
      throw new HTTPException(403, {
        message: "Cross-project task move is not enabled in this lane.",
      });
    }
    return withProjectTransaction(
      this.database,
      context,
      "write",
      async (database, sourceContext) => {
        const destinationContext = await resolveTaskerProjectAccess(
          database,
          sourceContext,
          {
            access: "write",
            projectPublicId: requestedProjectPublicId,
            lockAuthorityRows: true,
          },
        );
        return this.listColumnsFromDatabase(database, destinationContext);
      },
    );
  }

  async createColumn(
    context: TaskerAuthorizationContext,
    input: CreateColumnInput,
  ): Promise<ColumnView> {
    const slug = toSlug(input.name);
    if (!slug) {
      throw new HTTPException(400, {
        message: "Column name must contain at least one alphanumeric character",
      });
    }
    if ((VIRTUAL_STATUSES as readonly string[]).includes(slug)) {
      throw new HTTPException(409, {
        message: `Column slug "${slug}" is reserved for virtual task statuses`,
      });
    }

    try {
      return await withProjectWriteTransaction(
        this.database,
        context,
        async (database, liveContext) => {
          await acquireColumnPositionAllocationLock(
            database,
            liveContext.projectInternalId,
          );
          const existing = await database
            .select({ id: columnTable.id })
            .from(columnTable)
            .where(
              and(
                eq(columnTable.projectId, liveContext.projectInternalId),
                eq(columnTable.slug, slug),
              ),
            );
          if (existing.length > 0) {
            throw new HTTPException(409, {
              message: `Column with slug "${slug}" already exists in this project`,
            });
          }

          const [maximum] = await database
            .select({
              maxPosition: sql<number>`COALESCE(MAX(${columnTable.position}), -1)`,
            })
            .from(columnTable)
            .where(eq(columnTable.projectId, liveContext.projectInternalId));
          const position = Number(maximum?.maxPosition ?? -1) + 1;

          const [created] = await database
            .insert(columnTable)
            .values({
              projectId: liveContext.projectInternalId,
              name: input.name,
              slug,
              position,
              icon: input.icon || null,
              color: input.color || null,
              isFinal: input.isFinal ?? false,
            })
            .returning(selectedColumnFields);
          if (!created) {
            throw new HTTPException(500, { message: "Failed to create column" });
          }
          return columnView(created, liveContext);
        },
      );
    } catch (error) {
      if (isColumnSlugConflict(error)) {
        throw new HTTPException(409, {
          message: `Column with slug "${slug}" already exists in this project`,
        });
      }
      throw error;
    }
  }

  async reorderColumns(
    context: TaskerAuthorizationContext,
    columns: Array<{ id: string; position: number }>,
  ): Promise<ColumnView[]> {
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        await acquireColumnPositionAllocationLock(
          database,
          liveContext.projectInternalId,
        );
        const existingColumns = await database
          .select({ id: columnTable.id, position: columnTable.position })
          .from(columnTable)
          .where(eq(columnTable.projectId, liveContext.projectInternalId))
          .orderBy(asc(columnTable.position))
          .for("update", { of: lockTarget(columnTable) });
        const requestedIds = new Set(columns.map(({ id }) => id));
        const requestedPositions = new Set(
          columns.map(({ position }) => position),
        );
        const isCompleteUniquePermutation =
          columns.length === existingColumns.length &&
          requestedIds.size === columns.length &&
          requestedPositions.size === columns.length &&
          columns.every(
            ({ position }) =>
              Number.isInteger(position) &&
              position >= 0 &&
              position < columns.length,
          ) &&
          existingColumns.every(({ id }) => requestedIds.has(id));
        if (!isCompleteUniquePermutation) {
          throw new HTTPException(400, {
            message:
              "Column order must be a complete unique permutation of this project's columns",
          });
        }
        for (const column of columns) {
          const [updated] = await database
            .update(columnTable)
            .set({ position: column.position })
            .where(
              and(
                eq(columnTable.id, column.id),
                eq(columnTable.projectId, liveContext.projectInternalId),
              ),
            )
            .returning({ id: columnTable.id });
          if (!updated) {
            throw new HTTPException(400, {
              message: `Column ${column.id} does not belong to this project`,
            });
          }
        }
        return this.listColumnsFromDatabase(database, liveContext);
      },
    );
  }

  async updateColumn(
    context: TaskerAuthorizationContext,
    columnId: string,
    input: UpdateColumnInput,
  ): Promise<ColumnView> {
    if (input.name !== undefined && !toSlug(input.name)) {
      throw new HTTPException(400, {
        message: "Column name must contain at least one alphanumeric character",
      });
    }
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const [updated] = await database
          .update(columnTable)
          .set({
            ...(input.name !== undefined ? { name: input.name } : {}),
            ...(input.icon !== undefined ? { icon: input.icon } : {}),
            ...(input.color !== undefined ? { color: input.color } : {}),
            ...(input.isFinal !== undefined ? { isFinal: input.isFinal } : {}),
          })
          .where(
            and(
              eq(columnTable.id, columnId),
              eq(columnTable.projectId, liveContext.projectInternalId),
            ),
          )
          .returning(selectedColumnFields);
        if (!updated) {
          throw new HTTPException(404, { message: "Column not found" });
        }
        return columnView(updated, liveContext);
      },
    );
  }

  async deleteColumn(
    context: TaskerAuthorizationContext,
    columnId: string,
  ): Promise<ColumnView> {
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const [existing] = await database
          .select(selectedColumnFields)
          .from(columnTable)
          .where(
            and(
              eq(columnTable.id, columnId),
              eq(columnTable.projectId, liveContext.projectInternalId),
            ),
          )
          .limit(1)
          .for("update", { of: lockTarget(columnTable) });
        if (!existing) {
          throw new HTTPException(404, { message: "Column not found" });
        }

        const [{ count }] = await database
          .select({ count: sql<number>`count(*)` })
          .from(taskTable)
          .where(
            and(
              eq(taskTable.columnId, columnId),
              eq(taskTable.projectId, liveContext.projectInternalId),
            ),
          );
        if (Number(count ?? 0) > 0) {
          throw new HTTPException(409, {
            message:
              "Cannot delete column that contains tasks. Move or delete tasks first.",
          });
        }

        await database.delete(columnTable).where(
          and(
            eq(columnTable.id, columnId),
            eq(columnTable.projectId, liveContext.projectInternalId),
          ),
        );
        return columnView(existing, liveContext);
      },
    );
  }
}
