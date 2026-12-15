import { and, asc, eq, isNull } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { assertCurrentProjectMembership } from "../current-project-membership.js";
import { lockTarget } from "../database/lock-target.js";
import type { TaskerDatabase } from "../database/session-store.js";
import { activityTable, labelTable, taskTable } from "../database/schema.js";
import { withProjectWriteTransaction } from "../project-transaction-lock.js";
import type { CreateLabelInput, LabelView } from "./routes.js";

const selectedLabelFields = {
  id: labelTable.id,
  name: labelTable.name,
  color: labelTable.color,
  createdAt: labelTable.createdAt,
  taskId: labelTable.taskId,
};

type SelectedLabel = {
  id: string;
  name: string;
  color: string;
  createdAt: Date;
  taskId: string | null;
};

const labelView = (
  label: SelectedLabel,
  context: TaskerAuthorizationContext,
): LabelView => ({
  ...label,
  createdAt: label.createdAt.toISOString(),
  workspaceId: context.organizationPublicId,
});

export class DrizzleLabelService {
  constructor(private readonly database: TaskerDatabase) {}

  private async assertTaskInProject(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
    taskId: string,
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
    if (!task) throw new HTTPException(404, { message: "Task not found" });
  }

  private async getLabelFromDatabase(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
    labelId: string,
    lockForUpdate = false,
  ): Promise<SelectedLabel> {
    const query = database
      .select(selectedLabelFields)
      .from(labelTable)
      .where(
        and(
          eq(labelTable.id, labelId),
          eq(labelTable.projectId, context.projectInternalId),
        ),
      )
      .limit(1);
    const [label] = lockForUpdate
      ? await query.for("update", { of: lockTarget(labelTable) })
      : await query;
    if (!label) throw new HTTPException(404, { message: "Label not found" });
    return label;
  }

  private async createLabelInDatabase(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
    input: CreateLabelInput,
    taskAlreadyLocked = false,
  ): Promise<LabelView> {
    if (input.taskId && !taskAlreadyLocked) {
      await this.assertTaskInProject(database, context, input.taskId);
    }
    const [inserted] = await database
      .insert(labelTable)
      .values({
        projectId: context.projectInternalId,
        taskId: input.taskId ?? null,
        name: input.name,
        color: input.color,
      })
      .onConflictDoNothing(
        input.taskId
          ? { target: [labelTable.taskId, labelTable.name] }
          : {
              target: [labelTable.projectId, labelTable.name],
              where: isNull(labelTable.taskId),
            },
      )
      .returning(selectedLabelFields);
    const label =
      inserted ??
      (
        await database
          .select(selectedLabelFields)
          .from(labelTable)
          .where(
            and(
              eq(labelTable.projectId, context.projectInternalId),
              eq(labelTable.name, input.name),
              input.taskId
                ? eq(labelTable.taskId, input.taskId)
                : isNull(labelTable.taskId),
            ),
          )
          .limit(1)
      )[0];
    if (!label) {
      throw new HTTPException(500, {
        message: "Failed to create or resolve label",
      });
    }
    if (inserted && input.taskId) {
      await database.insert(activityTable).values({
        taskId: input.taskId,
        type: "label_created",
        userId: context.userId,
        eventData: { labelId: label.id, labelName: label.name },
      });
    }
    return labelView(label, context);
  }

  async listTaskLabels(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<LabelView[]> {
    await assertCurrentProjectMembership(this.database, context, "read");
    const labels = await this.database
      .select(selectedLabelFields)
      .from(labelTable)
      .innerJoin(taskTable, eq(labelTable.taskId, taskTable.id))
      .where(
        and(
          eq(labelTable.taskId, taskId),
          eq(labelTable.projectId, context.projectInternalId),
          eq(taskTable.projectId, context.projectInternalId),
        ),
      )
      .orderBy(asc(labelTable.name));
    return labels.map((label) => labelView(label, context));
  }

  async listProjectLabels(
    context: TaskerAuthorizationContext,
  ): Promise<LabelView[]> {
    await assertCurrentProjectMembership(this.database, context, "read");
    const labels = await this.database
      .select(selectedLabelFields)
      .from(labelTable)
      .where(eq(labelTable.projectId, context.projectInternalId))
      .orderBy(asc(labelTable.name));
    return labels.map((label) => labelView(label, context));
  }

  async getLabel(
    context: TaskerAuthorizationContext,
    labelId: string,
  ): Promise<LabelView> {
    await assertCurrentProjectMembership(this.database, context, "read");
    return labelView(
      await this.getLabelFromDatabase(this.database, context, labelId),
      context,
    );
  }

  async createLabel(
    context: TaskerAuthorizationContext,
    input: CreateLabelInput,
  ): Promise<LabelView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      (database, liveContext) =>
        this.createLabelInDatabase(database, liveContext, input),
    );
  }

  async assignLabel(
    context: TaskerAuthorizationContext,
    labelId: string,
    taskId: string,
  ): Promise<LabelView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        await this.assertTaskInProject(database, liveContext, taskId);
        const label = await this.getLabelFromDatabase(
          database,
          liveContext,
          labelId,
          true,
        );
        return this.createLabelInDatabase(database, liveContext, {
          name: label.name,
          color: label.color,
          taskId,
        }, true);
      },
    );
  }

  async unassignLabel(
    context: TaskerAuthorizationContext,
    labelId: string,
  ): Promise<LabelView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const candidate = await this.getLabelFromDatabase(
          database,
          liveContext,
          labelId,
        );
        if (!candidate.taskId) {
          throw new HTTPException(400, {
            message: "Label is not assigned to a task",
          });
        }
        await this.assertTaskInProject(
          database,
          liveContext,
          candidate.taskId,
        );
        const label = await this.getLabelFromDatabase(
          database,
          liveContext,
          labelId,
          true,
        );
        if (label.taskId !== candidate.taskId) {
          throw new HTTPException(409, {
            message: "Label assignment changed; retry the request",
          });
        }
        await database.delete(labelTable).where(
          and(
            eq(labelTable.id, labelId),
            eq(labelTable.projectId, liveContext.projectInternalId),
          ),
        );
        await database.insert(activityTable).values({
          taskId: label.taskId,
          type: "label_unassigned",
          userId: liveContext.userId,
          eventData: { labelId, labelName: label.name },
        });
        return { ...labelView(label, liveContext), taskId: null };
      },
    );
  }

  async updateLabel(
    context: TaskerAuthorizationContext,
    labelId: string,
    input: { name: string; color: string },
  ): Promise<LabelView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const candidate = await this.getLabelFromDatabase(
          database,
          liveContext,
          labelId,
        );
        if (candidate.taskId) {
          await this.assertTaskInProject(
            database,
            liveContext,
            candidate.taskId,
          );
        }
        const existing = await this.getLabelFromDatabase(
          database,
          liveContext,
          labelId,
          true,
        );
        if (existing.taskId !== candidate.taskId) {
          throw new HTTPException(409, {
            message: "Label assignment changed; retry the request",
          });
        }
        const [updated] = await database
          .update(labelTable)
          .set({ name: input.name, color: input.color })
          .where(
            and(
              eq(labelTable.id, labelId),
              eq(labelTable.projectId, liveContext.projectInternalId),
            ),
          )
          .returning(selectedLabelFields);
        if (!updated) {
          throw new HTTPException(404, { message: "Label not found" });
        }
        if (!existing.taskId) {
          await database
            .update(labelTable)
            .set({ name: input.name, color: input.color })
            .where(
              and(
                eq(labelTable.projectId, liveContext.projectInternalId),
                eq(labelTable.name, existing.name),
              ),
            );
        }
        return labelView(updated, liveContext);
      },
    );
  }

  async deleteLabel(
    context: TaskerAuthorizationContext,
    labelId: string,
  ): Promise<LabelView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const candidate = await this.getLabelFromDatabase(
          database,
          liveContext,
          labelId,
        );
        if (candidate.taskId) {
          await this.assertTaskInProject(
            database,
            liveContext,
            candidate.taskId,
          );
        }
        const existing = await this.getLabelFromDatabase(
          database,
          liveContext,
          labelId,
          true,
        );
        if (existing.taskId !== candidate.taskId) {
          throw new HTTPException(409, {
            message: "Label assignment changed; retry the request",
          });
        }
        if (existing.taskId) {
          const [deleted] = await database
            .delete(labelTable)
            .where(
              and(
                eq(labelTable.id, labelId),
                eq(labelTable.projectId, liveContext.projectInternalId),
              ),
            )
            .returning(selectedLabelFields);
          if (!deleted) {
            throw new HTTPException(404, { message: "Label not found" });
          }
          await database.insert(activityTable).values({
            taskId: existing.taskId,
            type: "label_deleted",
            userId: liveContext.userId,
            eventData: { labelId, labelName: existing.name },
          });
          return labelView(deleted, liveContext);
        }
        await database.delete(labelTable).where(
          and(
            eq(labelTable.projectId, liveContext.projectInternalId),
            eq(labelTable.name, existing.name),
          ),
        );
        return labelView(existing, liveContext);
      },
    );
  }
}
