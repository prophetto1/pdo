import { randomUUID } from "node:crypto";

import {
  and,
  asc,
  eq,
  inArray,
  isNull,
  max,
} from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { assertCurrentProjectMembership } from "../current-project-membership.js";
import type { TaskerDatabase } from "../database/session-store.js";
import {
  activityTable,
  columnTable,
  externalLinkTable,
  importBatchTable,
  labelTable,
  liaProjectMembershipTable,
  liaProjectTable,
  liaUserTable,
  taskRelationTable,
  taskTable,
} from "../database/schema.js";
import { DrizzleTaskSettingsService } from "../task-settings/service.js";
import { acquireProjectTransactionLocks } from "../project-transaction-lock.js";
import { acquireTaskNumberAllocationLock } from "../task-numbering-lock.js";
import {
  planPortableTaskerImport,
  PORTABLE_TASKER_SCHEMA,
  sanitizePortableMetadata,
  validatePortableTaskerDocument,
  type PortableImportPlan,
  type PortableImportTarget,
  type PortableTaskerDocument,
} from "./document.js";
import type {
  PortableImportPreview,
  PortableImportReceipt,
} from "./routes.js";

type TaskerExecutor = TaskerDatabase;
const INSERT_BATCH_SIZE = 250;
const portableIdMappings = (): Record<string, string> =>
  Object.create(null) as Record<string, string>;

const iso = (value: Date): string => value.toISOString();
const isoOrNull = (value: Date | null): string | null =>
  value ? value.toISOString() : null;
const portableEmail = (value: string | null): string | null => {
  const normalized = value?.trim().toLowerCase() ?? "";
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(normalized)
    ? normalized
    : null;
};

const importValidationError = (errors: string[]) =>
  new HTTPException(422, {
    message: `Portable Tasker document cannot be imported: ${errors.join(" ")}`,
  });

export class DrizzleTaskerPortabilityService {
  constructor(
    private readonly database: TaskerDatabase,
    private readonly now: () => Date = () => new Date(),
  ) {}

  async exportProject(
    context: TaskerAuthorizationContext,
  ): Promise<PortableTaskerDocument> {
    await assertCurrentProjectMembership(this.database, context, "read");
    return this.database.transaction(
      async (transaction) => {
        const database = transaction as unknown as TaskerDatabase;
        await assertCurrentProjectMembership(database, context, "read");
        return this.exportProjectSnapshot(database, context);
      },
      { isolationLevel: "repeatable read", accessMode: "read only" },
    );
  }

  private async exportProjectSnapshot(
    database: TaskerExecutor,
    context: TaskerAuthorizationContext,
  ): Promise<PortableTaskerDocument> {
    const settings = await new DrizzleTaskSettingsService(
      database,
    ).getSettings(context);
    const columns = await database
      .select({
        id: columnTable.id,
        name: columnTable.name,
        slug: columnTable.slug,
        position: columnTable.position,
        icon: columnTable.icon,
        color: columnTable.color,
        isFinal: columnTable.isFinal,
        createdAt: columnTable.createdAt,
        updatedAt: columnTable.updatedAt,
      })
      .from(columnTable)
      .where(eq(columnTable.projectId, context.projectInternalId))
      .orderBy(asc(columnTable.position), asc(columnTable.id));
    const tasks = await database
      .select({
        id: taskTable.id,
        number: taskTable.number,
        title: taskTable.title,
        description: taskTable.description,
        status: taskTable.status,
        columnId: taskTable.columnId,
        position: taskTable.position,
        priority: taskTable.priority,
        startDate: taskTable.startDate,
        dueDate: taskTable.dueDate,
        assigneeEmail: liaUserTable.emailNormalized,
        createdAt: taskTable.createdAt,
        updatedAt: taskTable.updatedAt,
      })
      .from(taskTable)
      .leftJoin(liaUserTable, eq(taskTable.userId, liaUserTable.id))
      .where(eq(taskTable.projectId, context.projectInternalId))
      .orderBy(asc(taskTable.number), asc(taskTable.id));
    const labelRows = await database
      .select({
        id: labelTable.id,
        taskId: labelTable.taskId,
        name: labelTable.name,
        color: labelTable.color,
        createdAt: labelTable.createdAt,
        updatedAt: labelTable.updatedAt,
      })
      .from(labelTable)
      .where(eq(labelTable.projectId, context.projectInternalId))
      .orderBy(asc(labelTable.name), asc(labelTable.taskId), asc(labelTable.id));

    const taskIds = tasks.map((task) => task.id);
    const relations =
      taskIds.length === 0
        ? []
        : await database
            .select({
              id: taskRelationTable.id,
              sourceTaskId: taskRelationTable.sourceTaskId,
              targetTaskId: taskRelationTable.targetTaskId,
              relationType: taskRelationTable.relationType,
              createdAt: taskRelationTable.createdAt,
            })
            .from(taskRelationTable)
            .where(
              and(
                inArray(taskRelationTable.sourceTaskId, taskIds),
                inArray(taskRelationTable.targetTaskId, taskIds),
              ),
            )
            .orderBy(asc(taskRelationTable.createdAt), asc(taskRelationTable.id));
    const externalLinks =
      taskIds.length === 0
        ? []
        : await database
            .select({
              id: externalLinkTable.id,
              taskId: externalLinkTable.taskId,
              resourceType: externalLinkTable.resourceType,
              externalId: externalLinkTable.externalId,
              url: externalLinkTable.url,
              title: externalLinkTable.title,
              metadata: externalLinkTable.metadata,
              createdAt: externalLinkTable.createdAt,
              updatedAt: externalLinkTable.updatedAt,
            })
            .from(externalLinkTable)
            .where(inArray(externalLinkTable.taskId, taskIds))
            .orderBy(asc(externalLinkTable.createdAt), asc(externalLinkTable.id));
    const activities =
      taskIds.length === 0
        ? []
        : await database
            .select({
              id: activityTable.id,
              taskId: activityTable.taskId,
              type: activityTable.type,
              actorEmail: liaUserTable.emailNormalized,
              content: activityTable.content,
              eventData: activityTable.eventData,
              externalUserName: activityTable.externalUserName,
              externalUserAvatar: activityTable.externalUserAvatar,
              externalSource: activityTable.externalSource,
              externalUrl: activityTable.externalUrl,
              createdAt: activityTable.createdAt,
              updatedAt: activityTable.updatedAt,
            })
            .from(activityTable)
            .leftJoin(liaUserTable, eq(activityTable.userId, liaUserTable.id))
            .where(inArray(activityTable.taskId, taskIds))
            .orderBy(asc(activityTable.createdAt), asc(activityTable.id));

    const portableComments = activities.flatMap((activity) => {
      if (activity.type !== "comment" || !activity.content) return [];
      const authorEmail = portableEmail(
        activity.actorEmail ??
          (activity.externalSource === PORTABLE_TASKER_SCHEMA
            ? activity.externalUserName
            : null),
      );
      if (!authorEmail) return [];
      return [
        {
          id: activity.id,
          taskId: activity.taskId,
          authorEmail,
          content: activity.content,
          createdAt: iso(activity.createdAt),
          updatedAt: iso(activity.updatedAt),
        },
      ];
    });
    const portableCommentIds = new Set(
      portableComments.map((comment) => comment.id),
    );

    const paletteLabels = labelRows.filter((label) => label.taskId === null);
    const labelByName = new Map(
      paletteLabels.map((label) => [label.name, label]),
    );
    for (const assignment of labelRows.filter((label) => label.taskId !== null)) {
      if (!labelByName.has(assignment.name)) {
        labelByName.set(assignment.name, { ...assignment, taskId: null });
      }
    }
    const portableLabels = [...labelByName.values()].sort(
      (left, right) =>
        left.name.localeCompare(right.name) || left.id.localeCompare(right.id),
    );

    const document: PortableTaskerDocument = {
      schema: PORTABLE_TASKER_SCHEMA,
      exportedAt: this.now().toISOString(),
      source: {
        organizationPublicId: context.organizationPublicId,
        projectPublicId: context.projectPublicId,
        taskKey: settings.taskKey,
      },
      entities: {
        columns: columns.map((column) => ({
          ...column,
          createdAt: iso(column.createdAt),
          updatedAt: iso(column.updatedAt),
        })),
        tasks: tasks.map((task) => ({
          ...task,
          assigneeEmail: task.assigneeEmail?.toLowerCase() ?? null,
          startDate: isoOrNull(task.startDate),
          dueDate: isoOrNull(task.dueDate),
          createdAt: iso(task.createdAt),
          updatedAt: iso(task.updatedAt),
        })),
        labels: portableLabels.map((label) => ({
          id: label.id,
          name: label.name,
          color: label.color,
          createdAt: iso(label.createdAt),
          updatedAt: iso(label.updatedAt),
        })),
        taskLabels: labelRows
          .filter(
            (label): label is typeof label & { taskId: string } =>
              label.taskId !== null && taskIds.includes(label.taskId),
          )
          .map((assignment) => ({
            id: assignment.id,
            taskId: assignment.taskId,
            labelId: labelByName.get(assignment.name)?.id ?? assignment.id,
          })),
        comments: portableComments,
        relations: relations.map((relation) => ({
          ...relation,
          relationType: relation.relationType as
            | "subtask"
            | "blocks"
            | "related",
          createdAt: iso(relation.createdAt),
        })),
        externalLinks: externalLinks.map((link) => ({
          ...link,
          metadata: sanitizePortableMetadata(link.metadata),
          createdAt: iso(link.createdAt),
          updatedAt: iso(link.updatedAt),
        })),
        activities: activities
          .filter((activity) => !portableCommentIds.has(activity.id))
          .map((activity) => ({
            ...activity,
            actorEmail: activity.actorEmail?.toLowerCase() ?? null,
            eventData: sanitizePortableMetadata(activity.eventData),
            createdAt: iso(activity.createdAt),
            updatedAt: iso(activity.updatedAt),
          })),
      },
    };
    const validation = validatePortableTaskerDocument(document);
    if (validation.errors.length > 0 || !validation.document) {
      throw new HTTPException(500, {
        message: `Tasker export failed validation: ${validation.errors.join(" ")}`,
      });
    }
    return validation.document;
  }

  private async loadImportTarget(
    database: TaskerExecutor,
    context: TaskerAuthorizationContext,
  ): Promise<PortableImportTarget> {
    const members = await database
      .select({
        userId: liaProjectMembershipTable.userId,
        emailNormalized: liaUserTable.emailNormalized,
      })
      .from(liaProjectMembershipTable)
      .innerJoin(
        liaUserTable,
        eq(liaProjectMembershipTable.userId, liaUserTable.id),
      )
      .where(
        and(
          eq(liaProjectMembershipTable.projectId, context.projectInternalId),
          eq(
            liaProjectMembershipTable.organizationId,
            context.organizationInternalId,
          ),
          eq(liaProjectMembershipTable.status, "active"),
        ),
      )
      .orderBy(asc(liaUserTable.emailNormalized));
    const columns = await database
      .select({
        id: columnTable.id,
        name: columnTable.name,
        slug: columnTable.slug,
        position: columnTable.position,
        icon: columnTable.icon,
        color: columnTable.color,
        isFinal: columnTable.isFinal,
      })
      .from(columnTable)
      .where(eq(columnTable.projectId, context.projectInternalId))
      .orderBy(asc(columnTable.slug));
    const labels = await database
      .select({
        id: labelTable.id,
        name: labelTable.name,
        color: labelTable.color,
      })
      .from(labelTable)
      .where(
        and(
          eq(labelTable.projectId, context.projectInternalId),
          isNull(labelTable.taskId),
        ),
      )
      .orderBy(asc(labelTable.name));
    const [taskMaxima] = await database
      .select({
        maxTaskNumber: max(taskTable.number),
        maxTaskPosition: max(taskTable.position),
      })
      .from(taskTable)
      .where(eq(taskTable.projectId, context.projectInternalId));
    return {
      members,
      columns,
      labels,
      maxTaskNumber: Number(taskMaxima?.maxTaskNumber ?? 0),
      maxTaskPosition: Number(taskMaxima?.maxTaskPosition ?? 0),
    };
  }

  async previewImport(
    context: TaskerAuthorizationContext,
    input: unknown,
  ): Promise<PortableImportPreview> {
    await assertCurrentProjectMembership(this.database, context, "write");
    const validation = validatePortableTaskerDocument(input);
    if (!validation.document || !validation.digest) {
      return {
        schema: PORTABLE_TASKER_SCHEMA,
        digest: null,
        counts: validation.counts,
        warnings: validation.warnings,
        errors: validation.errors,
        identityMatches: [],
        canImport: false,
      };
    }
    const plan = planPortableTaskerImport(
      validation.document,
      await this.loadImportTarget(this.database, context),
    );
    const errors = [...validation.errors, ...plan.errors];
    return {
      schema: PORTABLE_TASKER_SCHEMA,
      digest: validation.digest,
      counts: validation.counts,
      warnings: [...validation.warnings, ...plan.warnings],
      errors,
      identityMatches: Object.keys(plan.identityMatches).sort(),
      canImport: errors.length === 0,
    };
  }

  async importProject(
    context: TaskerAuthorizationContext,
    input: unknown,
    idempotencyKey: string,
  ): Promise<PortableImportReceipt> {
    await assertCurrentProjectMembership(this.database, context, "write");
    const validation = validatePortableTaskerDocument(input);
    if (!validation.document || !validation.digest) {
      throw importValidationError(validation.errors);
    }
    const document = validation.document;
    const digest = validation.digest;

    return this.database.transaction(async (transaction) => {
      const database = transaction as unknown as TaskerDatabase;
      await acquireProjectTransactionLocks(
        database,
        [context.projectInternalId],
        "shared",
      );
      await assertCurrentProjectMembership(database, context, "write");
      const importBatchId = randomUUID();
      const [claimed] = await database
        .insert(importBatchTable)
        .values({
          id: importBatchId,
          projectId: context.projectInternalId,
          idempotencyKey,
          documentSha256: digest,
          actorUserId: context.userId,
          status: "running",
          receipt: {},
        })
        .onConflictDoNothing({
          target: [importBatchTable.projectId, importBatchTable.idempotencyKey],
        })
        .returning({ id: importBatchTable.id });
      if (!claimed) {
        const [existing] = await database
          .select({
            id: importBatchTable.id,
            documentSha256: importBatchTable.documentSha256,
            receipt: importBatchTable.receipt,
          })
          .from(importBatchTable)
          .where(
            and(
              eq(importBatchTable.projectId, context.projectInternalId),
              eq(importBatchTable.idempotencyKey, idempotencyKey),
            ),
          )
          .limit(1);
        if (!existing) {
          throw new HTTPException(409, {
            message: "The Tasker import batch could not be resolved.",
          });
        }
        if (existing.documentSha256 !== digest) {
          throw new HTTPException(409, {
            message:
              "Idempotency-Key was already used for a different Tasker document.",
          });
        }
        return {
          ...(existing.receipt as unknown as PortableImportReceipt),
          replayed: true,
        };
      }

      await acquireTaskNumberAllocationLock(
        database,
        context.projectInternalId,
      );
      const [project] = await database
        .select({ id: liaProjectTable.id })
        .from(liaProjectTable)
        .where(
          and(
            eq(liaProjectTable.id, context.projectInternalId),
            eq(liaProjectTable.organizationId, context.organizationInternalId),
          ),
        )
        .limit(1);
      if (!project) {
        throw new HTTPException(404, { message: "Project not found" });
      }

      const target = await this.loadImportTarget(database, context);
      const plan = planPortableTaskerImport(document, target);
      if (plan.errors.length > 0) throw importValidationError(plan.errors);
      const receipt = await this.insertPortableGraph(
        database,
        context,
        document,
        plan,
        {
          importBatchId,
          idempotencyKey,
          digest,
        },
      );
      await database
        .update(importBatchTable)
        .set({
          status: "completed",
          receipt: receipt as unknown as Record<string, unknown>,
          updatedAt: this.now(),
        })
        .where(
          and(
            eq(importBatchTable.id, importBatchId),
            eq(importBatchTable.projectId, context.projectInternalId),
          ),
        );
      return receipt;
    });
  }

  private async insertPortableGraph(
    database: TaskerExecutor,
    context: TaskerAuthorizationContext,
    document: PortableTaskerDocument,
    plan: PortableImportPlan,
    batch: { importBatchId: string; idempotencyKey: string; digest: string },
  ): Promise<PortableImportReceipt> {
    const columnMappings = portableIdMappings();
    let columnsCreated = 0;
    let columnsReused = 0;
    const sourceColumns = new Map(
      document.entities.columns.map((column) => [column.id, column]),
    );
    const columnValues: Array<typeof columnTable.$inferInsert> = [];
    for (const mapping of plan.columns) {
      const source = sourceColumns.get(mapping.sourceId);
      if (!source) throw importValidationError([`Missing column ${mapping.sourceId}.`]);
      if (mapping.targetId) {
        columnMappings[source.id] = mapping.targetId;
        columnsReused += 1;
        continue;
      }
      const targetId = randomUUID();
      columnMappings[source.id] = targetId;
      columnValues.push({
        id: targetId,
        projectId: context.projectInternalId,
        name: source.name,
        slug: source.slug,
        position: mapping.targetPosition,
        icon: source.icon,
        color: source.color,
        isFinal: source.isFinal,
        createdAt: new Date(source.createdAt),
        updatedAt: new Date(source.updatedAt),
      });
      columnsCreated += 1;
    }
    for (let index = 0; index < columnValues.length; index += INSERT_BATCH_SIZE) {
      await database
        .insert(columnTable)
        .values(columnValues.slice(index, index + INSERT_BATCH_SIZE));
    }

    const labelMappings = portableIdMappings();
    let labelsCreated = 0;
    let labelsReused = 0;
    const sourceLabels = new Map(
      document.entities.labels.map((label) => [label.id, label]),
    );
    const labelValues: Array<typeof labelTable.$inferInsert> = [];
    for (const mapping of plan.labels) {
      const source = sourceLabels.get(mapping.sourceId);
      if (!source) throw importValidationError([`Missing label ${mapping.sourceId}.`]);
      if (mapping.targetId) {
        labelMappings[source.id] = mapping.targetId;
        labelsReused += 1;
        continue;
      }
      const targetId = randomUUID();
      labelMappings[source.id] = targetId;
      labelValues.push({
        id: targetId,
        projectId: context.projectInternalId,
        taskId: null,
        name: source.name,
        color: source.color,
        createdAt: new Date(source.createdAt),
        updatedAt: new Date(source.updatedAt),
      });
      labelsCreated += 1;
    }
    for (let index = 0; index < labelValues.length; index += INSERT_BATCH_SIZE) {
      await database
        .insert(labelTable)
        .values(labelValues.slice(index, index + INSERT_BATCH_SIZE));
    }

    const taskMappings = portableIdMappings();
    const taskPlans = new Map(plan.tasks.map((task) => [task.sourceId, task]));
    const taskValues: Array<typeof taskTable.$inferInsert> = [];
    for (const source of document.entities.tasks) {
      const taskPlan = taskPlans.get(source.id);
      if (!taskPlan) throw importValidationError([`Missing task plan ${source.id}.`]);
      const targetId = randomUUID();
      taskMappings[source.id] = targetId;
      taskValues.push({
        id: targetId,
        projectId: context.projectInternalId,
        position: taskPlan.targetPosition,
        number: taskPlan.targetNumber,
        userId: taskPlan.assigneeUserId,
        title: source.title,
        description: source.description,
        status: source.status,
        columnId: source.columnId ? columnMappings[source.columnId] : null,
        priority: source.priority,
        startDate: source.startDate ? new Date(source.startDate) : null,
        dueDate: source.dueDate ? new Date(source.dueDate) : null,
        createdAt: new Date(source.createdAt),
        updatedAt: new Date(source.updatedAt),
      });
    }
    for (let index = 0; index < taskValues.length; index += INSERT_BATCH_SIZE) {
      await database
        .insert(taskTable)
        .values(taskValues.slice(index, index + INSERT_BATCH_SIZE));
    }

    const taskLabelMappings = portableIdMappings();
    const commentMappings = portableIdMappings();
    const relationMappings = portableIdMappings();
    const externalLinkMappings = portableIdMappings();
    const taskLabelValues: Array<typeof labelTable.$inferInsert> = [];
    for (const assignment of document.entities.taskLabels) {
      const label = sourceLabels.get(assignment.labelId);
      const targetTaskId = taskMappings[assignment.taskId];
      if (!label || !targetTaskId) {
        throw importValidationError([
          `Task label ${assignment.id} could not be mapped.`,
        ]);
      }
      const targetId = randomUUID();
      taskLabelMappings[assignment.id] = targetId;
      taskLabelValues.push({
        id: targetId,
        projectId: context.projectInternalId,
        taskId: targetTaskId,
        name: label.name,
        color: label.color,
      });
    }
    for (
      let index = 0;
      index < taskLabelValues.length;
      index += INSERT_BATCH_SIZE
    ) {
      await database
        .insert(labelTable)
        .values(taskLabelValues.slice(index, index + INSERT_BATCH_SIZE));
    }

    const commentValues: Array<typeof activityTable.$inferInsert> = [];
    for (const comment of document.entities.comments) {
      const targetTaskId = taskMappings[comment.taskId];
      if (!targetTaskId) {
        throw importValidationError([`Comment ${comment.id} could not be mapped.`]);
      }
      const targetId = randomUUID();
      commentMappings[comment.id] = targetId;
      commentValues.push({
        id: targetId,
        taskId: targetTaskId,
        type: "comment",
        userId: null,
        content: comment.content,
        externalUserName: comment.authorEmail,
        externalSource: PORTABLE_TASKER_SCHEMA,
        createdAt: new Date(comment.createdAt),
        updatedAt: new Date(comment.updatedAt),
      });
    }
    for (let index = 0; index < commentValues.length; index += INSERT_BATCH_SIZE) {
      await database
        .insert(activityTable)
        .values(commentValues.slice(index, index + INSERT_BATCH_SIZE));
    }

    const relationValues: Array<typeof taskRelationTable.$inferInsert> = [];
    for (const relation of document.entities.relations) {
      const sourceTaskId = taskMappings[relation.sourceTaskId];
      const targetTaskId = taskMappings[relation.targetTaskId];
      if (!sourceTaskId || !targetTaskId) {
        throw importValidationError([`Relation ${relation.id} could not be mapped.`]);
      }
      const targetId = randomUUID();
      relationMappings[relation.id] = targetId;
      relationValues.push({
        id: targetId,
        sourceTaskId,
        targetTaskId,
        relationType: relation.relationType,
        createdAt: new Date(relation.createdAt),
      });
    }
    for (
      let index = 0;
      index < relationValues.length;
      index += INSERT_BATCH_SIZE
    ) {
      await database
        .insert(taskRelationTable)
        .values(relationValues.slice(index, index + INSERT_BATCH_SIZE));
    }

    const externalLinkValues: Array<typeof externalLinkTable.$inferInsert> = [];
    for (const link of document.entities.externalLinks) {
      const targetTaskId = taskMappings[link.taskId];
      if (!targetTaskId) {
        throw importValidationError([`External link ${link.id} could not be mapped.`]);
      }
      const targetId = randomUUID();
      externalLinkMappings[link.id] = targetId;
      externalLinkValues.push({
        id: targetId,
        taskId: targetTaskId,
        integrationId: null,
        resourceType: link.resourceType,
        externalId: link.externalId,
        url: link.url,
        title: link.title,
        metadata: sanitizePortableMetadata(link.metadata),
        createdAt: new Date(link.createdAt),
        updatedAt: new Date(link.updatedAt),
      });
    }
    for (
      let index = 0;
      index < externalLinkValues.length;
      index += INSERT_BATCH_SIZE
    ) {
      await database
        .insert(externalLinkTable)
        .values(externalLinkValues.slice(index, index + INSERT_BATCH_SIZE));
    }

    return {
      importBatchId: batch.importBatchId,
      idempotencyKey: batch.idempotencyKey,
      documentSha256: batch.digest,
      replayed: false,
      counts: {
        tasks: document.entities.tasks.length,
        columnsCreated,
        columnsReused,
        labelsCreated,
        labelsReused,
        taskLabels: document.entities.taskLabels.length,
        comments: document.entities.comments.length,
        relations: document.entities.relations.length,
        externalLinks: document.entities.externalLinks.length,
      },
      mappings: {
        columns: columnMappings,
        tasks: taskMappings,
        labels: labelMappings,
        taskLabels: taskLabelMappings,
        comments: commentMappings,
        relations: relationMappings,
        externalLinks: externalLinkMappings,
      },
    };
  }
}
