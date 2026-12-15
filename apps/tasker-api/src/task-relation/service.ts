import { and, asc, eq, inArray, or } from "drizzle-orm";
import { alias } from "drizzle-orm/pg-core";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { assertCurrentProjectMembership } from "../current-project-membership.js";
import { lockTarget } from "../database/lock-target.js";
import type { TaskerDatabase } from "../database/session-store.js";
import {
  liaUserTable,
  taskRelationTable,
  taskTable,
} from "../database/schema.js";
import { withProjectWriteTransaction } from "../project-transaction-lock.js";
import type {
  CreateTaskRelationInput,
  RelatedTaskView,
  TaskRelationView,
} from "./routes.js";

const selectedRelationFields = {
  id: taskRelationTable.id,
  sourceTaskId: taskRelationTable.sourceTaskId,
  targetTaskId: taskRelationTable.targetTaskId,
  relationType: taskRelationTable.relationType,
  createdAt: taskRelationTable.createdAt,
};

const sourceTaskTable = alias(taskTable, "relation_source_task");
const targetTaskTable = alias(taskTable, "relation_target_task");

type SelectedRelation = {
  id: string;
  sourceTaskId: string;
  targetTaskId: string;
  relationType: string;
  createdAt: Date;
};

const relationView = (
  relation: SelectedRelation,
  sourceTask: RelatedTaskView | null = null,
  targetTask: RelatedTaskView | null = null,
): TaskRelationView => ({
  ...relation,
  createdAt: relation.createdAt.toISOString(),
  sourceTask,
  targetTask,
});

export class DrizzleTaskRelationService {
  constructor(private readonly database: TaskerDatabase) {}

  private async assertTaskInProject(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
    taskId: string,
    kind = "Task",
  ): Promise<void> {
    const [task] = await database
      .select({ id: taskTable.id })
      .from(taskTable)
      .where(
        and(
          eq(taskTable.id, taskId),
          eq(taskTable.projectId, context.projectInternalId),
        ),
      )
      .limit(1)
      .for("share", { of: lockTarget(taskTable) });
    if (!task) throw new HTTPException(404, { message: `${kind} not found` });
  }

  private async assertTasksInProject(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
    tasks: readonly { id: string; kind: string }[],
  ): Promise<void> {
    const taskIds = [...new Set(tasks.map((task) => task.id))].sort();
    const rows = await database
      .select({ id: taskTable.id })
      .from(taskTable)
      .where(
        and(
          eq(taskTable.projectId, context.projectInternalId),
          inArray(taskTable.id, taskIds),
        ),
      )
      .orderBy(asc(taskTable.id))
      .for("share", { of: lockTarget(taskTable) });
    const found = new Set(rows.map((row) => row.id));
    for (const task of tasks) {
      if (!found.has(task.id)) {
        throw new HTTPException(404, { message: `${task.kind} not found` });
      }
    }
  }

  async listRelations(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<TaskRelationView[]> {
    await assertCurrentProjectMembership(this.database, context, "read");
    await this.assertTaskInProject(this.database, context, taskId);
    const relations = await this.database
      .select(selectedRelationFields)
      .from(taskRelationTable)
      .innerJoin(
        sourceTaskTable,
        eq(taskRelationTable.sourceTaskId, sourceTaskTable.id),
      )
      .innerJoin(
        targetTaskTable,
        eq(taskRelationTable.targetTaskId, targetTaskTable.id),
      )
      .where(
        and(
          or(
            eq(taskRelationTable.sourceTaskId, taskId),
            eq(taskRelationTable.targetTaskId, taskId),
          ),
          eq(sourceTaskTable.projectId, context.projectInternalId),
          eq(targetTaskTable.projectId, context.projectInternalId),
        ),
      );
    const taskIds = [
      ...new Set(
        relations.flatMap((relation) => [
          relation.sourceTaskId,
          relation.targetTaskId,
        ]),
      ),
    ];
    if (taskIds.length === 0) return [];

    const taskRows = await this.database
      .select({
        id: taskTable.id,
        title: taskTable.title,
        status: taskTable.status,
        priority: taskTable.priority,
        number: taskTable.number,
        userId: taskTable.userId,
        assigneeName: liaUserTable.displayName,
      })
      .from(taskTable)
      .leftJoin(liaUserTable, eq(taskTable.userId, liaUserTable.id))
      .where(
        and(
          eq(taskTable.projectId, context.projectInternalId),
          inArray(taskTable.id, taskIds),
        ),
      );
    const tasks = new Map<string, RelatedTaskView>();
    for (const task of taskRows) {
      tasks.set(task.id, { ...task, projectId: context.projectPublicId });
    }
    return relations.map((relation) =>
      relationView(
        relation,
        tasks.get(relation.sourceTaskId) ?? null,
        tasks.get(relation.targetTaskId) ?? null,
      ),
    );
  }

  async createRelation(
    context: TaskerAuthorizationContext,
    input: CreateTaskRelationInput,
  ): Promise<TaskRelationView> {
    if (input.sourceTaskId === input.targetTaskId) {
      throw new HTTPException(400, {
        message: "Cannot create a relation between a task and itself",
      });
    }
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        await this.assertTasksInProject(database, liveContext, [
          { id: input.sourceTaskId, kind: "Source task" },
          { id: input.targetTaskId, kind: "Target task" },
        ]);
        const existing = await database
          .select({ id: taskRelationTable.id })
          .from(taskRelationTable)
          .where(
            and(
              eq(taskRelationTable.relationType, input.relationType),
              or(
                and(
                  eq(taskRelationTable.sourceTaskId, input.sourceTaskId),
                  eq(taskRelationTable.targetTaskId, input.targetTaskId),
                ),
                and(
                  eq(taskRelationTable.sourceTaskId, input.targetTaskId),
                  eq(taskRelationTable.targetTaskId, input.sourceTaskId),
                ),
              ),
            ),
          )
          .limit(1);
        if (existing.length > 0) {
          throw new HTTPException(409, {
            message: "This relation already exists",
          });
        }
        const [created] = await database
          .insert(taskRelationTable)
          .values(input)
          .returning(selectedRelationFields);
        if (!created) {
          throw new HTTPException(500, {
            message: "Failed to create task relation",
          });
        }
        return relationView(created);
      },
    );
  }

  async deleteRelation(
    context: TaskerAuthorizationContext,
    relationId: string,
  ): Promise<TaskRelationView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const [candidate] = await database
          .select({
            sourceTaskId: taskRelationTable.sourceTaskId,
            targetTaskId: taskRelationTable.targetTaskId,
          })
          .from(taskRelationTable)
          .where(eq(taskRelationTable.id, relationId))
          .limit(1);
        if (!candidate) {
          throw new HTTPException(404, { message: "Task relation not found" });
        }
        await this.assertTasksInProject(database, liveContext, [
          { id: candidate.sourceTaskId, kind: "Task relation" },
          { id: candidate.targetTaskId, kind: "Task relation" },
        ]);
        const [scopedRelation] = await database
          .select({ id: taskRelationTable.id })
          .from(taskRelationTable)
          .where(
            and(
              eq(taskRelationTable.id, relationId),
              eq(taskRelationTable.sourceTaskId, candidate.sourceTaskId),
              eq(taskRelationTable.targetTaskId, candidate.targetTaskId),
            ),
          )
          .limit(1)
          .for("update", { of: lockTarget(taskRelationTable) });
        if (!scopedRelation) {
          throw new HTTPException(404, { message: "Task relation not found" });
        }
        const [deleted] = await database
          .delete(taskRelationTable)
          .where(eq(taskRelationTable.id, relationId))
          .returning(selectedRelationFields);
        if (!deleted) {
          throw new HTTPException(404, { message: "Task relation not found" });
        }
        return relationView(deleted);
      },
    );
  }
}
