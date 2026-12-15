/** Native task commands and recovery for the private Lia listener. */
import { and, eq } from "drizzle-orm";
import type { TaskerAuthorizationContext } from "./app.js";
import {
  checkLockedCredential,
  resolveLockedProjectAccess,
} from "./database/authority.js";
import {
  acquireTaskCommandLock,
  insertTaskCommandReceipt,
  otherActorHasTaskCommand,
  readTaskCommandReceipt,
  type TaskCommandKey,
  type TaskCommandReceipt,
} from "./database/command-receipt.js";
import { lockTarget } from "./database/lock-target.js";
import { postgresErrorCode } from "./database/postgres-error.js";
import { taskTable } from "./database/schema.js";
import { projectLiaTaskDetail, type LiaTaskDetail } from "./lia-task-detail.js";
import { LiaTaskFailure } from "./lia-task-failure.js";
import { NativeTaskOperation, type NativeTaskTelemetry } from "./lia-task-telemetry.js";
import type { LiaTaskCommand, LiaTaskRequest } from "./lia-task-request.js";
import {
  runLiaTaskTransaction,
  type LiaTaskConnectionFactory,
  type LiaTaskTransaction,
} from "./lia-task-transaction.js";
import { runTaskerBestEffort } from "./observability.js";
import { acquireProjectTransactionLocks } from "./project-transaction-lock.js";
import { DrizzleTaskService } from "./task/service.js";
import { DrizzleActivityService } from "./activity/service.js";
import {
  projectLiaTaskBoard,
  projectLiaTaskActivity,
  type LiaTaskBoard,
  type LiaTaskActivityPage,
} from "./lia-task-read.js";
import type { CreateTaskInput } from "./task/routes.js";
import type { TaskFieldPatch, TaskWriteResult } from "./task/write-unit.js";

type SupportedRequest = Extract<
  LiaTaskRequest,
  {
    operationId:
      | "lia_tasks_create_task_v1"
      | "lia_tasks_patch_task_v1"
      | "lia_tasks_read_task_v1"
      | "lia_tasks_read_command_v1"
      | "lia_tasks_read_board_v1"
      | "lia_tasks_read_activity_v1";
  }
>;

export type LiaTaskCommandLookup =
  | Readonly<{
      command_id: string;
      state: "not_observed";
      retry_after_ms: 1000;
    }>
  | Readonly<{
      command_id: string;
      state: "committed";
      operation_id: TaskCommandReceipt["operationId"];
      task_id: string;
      committed_at: string;
      http_status: 200 | 201;
      response: LiaTaskDetail | null;
      response_expired: boolean;
    }>;
export type LiaTaskCommandResult = Readonly<{
  status: 200 | 201;
  result:
    LiaTaskDetail | LiaTaskCommandLookup | LiaTaskBoard | LiaTaskActivityPage;
  commandId?: string;
  replayed?: boolean;
}>;
type TaskChanged = Readonly<{
  context: Readonly<TaskerAuthorizationContext>;
  taskId: string;
}>;
type NotificationsCreated = Readonly<{
  organizationPublicId: string;
  projectPublicId: string;
  recipientUserIds: readonly string[];
}>;
export type LiaTaskCommandEffects = {
  onTaskChanged?: (event: TaskChanged) => void | Promise<void>;
  onNotificationsCreated?: (
    event: NotificationsCreated,
  ) => void | Promise<void>;
  /** Restricted audit only: contains accountable IDs, never task content. */
  onCommittedAudit?: (
    event: Readonly<{
      event: "lia.tasks.command.committed";
      requestId: string;
      commandId: string;
      actorUserId: string;
      credentialKind: "user_session" | "user_api_key";
      credentialId: string;
      organizationId: string;
      projectId: string;
      operationId: TaskCommandReceipt["operationId"];
      taskId: string;
      activityIds: readonly string[];
      outcome: "committed";
    }>,
  ) => void | Promise<void>;
};

async function authorityCall<T>(call: () => Promise<T>): Promise<T> {
  try {
    return await call();
  } catch (error) {
    if (
      ["42883", "42501", "3F000", "42P01"].includes(
        postgresErrorCode(error) ?? "",
      )
    )
      throw new LiaTaskFailure("task_domain_unavailable");
    throw error;
  }
}

async function currentAuthority(
  scope: LiaTaskTransaction,
  request: SupportedRequest,
  observation: NativeTaskOperation,
): Promise<Readonly<TaskerAuthorizationContext>> {
  const { authority: a } = request;
  const identity = {
    userId: a.sub.slice(5),
    organizationInternalId: a.organization_id,
    organizationPublicId: a.organization_public_id,
  };
  await observedLock(observation, () => acquireProjectTransactionLocks(
    scope.database, [a.project_internal_id], "shared",
  ));
  scope.guard();
  const rows = await authorityCall(async () =>
    resolveLockedProjectAccess(scope.database, identity, {
      access: "read",
      projectInternalId: a.project_internal_id,
      projectPublicId: a.project_id,
    }),
  );
  scope.guard();
  const row = rows[0];
  if (
    rows.length !== 1 ||
    !row ||
    row.organizationInternalId !== a.organization_id ||
    row.organizationPublicId !== a.organization_public_id ||
    row.projectInternalId !== a.project_internal_id ||
    row.projectPublicId !== a.project_id ||
    !["owner", "editor", "viewer"].includes(row.membershipRole)
  )
    throw new LiaTaskFailure("resource_not_found");
  const admitted = await authorityCall(() =>
    checkLockedCredential(
      scope.database,
      identity.userId,
      a.credential_kind,
      a.credential_id,
    ),
  );
  scope.guard();
  if (!admitted) throw new LiaTaskFailure("credential_revoked");
  if (a.access === "write" && row.membershipRole === "viewer")
    throw new LiaTaskFailure("write_forbidden");
  return Object.freeze({
    ...identity,
    projectInternalId: row.projectInternalId,
    projectPublicId: row.projectPublicId,
    membershipRole:
      row.membershipRole as TaskerAuthorizationContext["membershipRole"],
  });
}

async function observedLock<T>(observation: NativeTaskOperation, query: () => Promise<T>): Promise<T> {
  const wait = observation.wait();
  try {
    const result = await query();
    wait.finish("success");
    return result;
  } catch (error) {
    wait.finish("failed");
    throw error;
  }
}

async function taskStillInScope(
  scope: LiaTaskTransaction,
  context: TaskerAuthorizationContext,
  taskId: string,
): Promise<boolean> {
  const rows = await scope.database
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
  scope.guard();
  return rows.length === 1;
}

function keyFor(
  context: TaskerAuthorizationContext,
  commandId: string,
): TaskCommandKey {
  return {
    projectId: context.projectInternalId,
    actorUserId: context.userId,
    commandId,
  };
}
const instant = (value: string | null) =>
  value === null ? null : value + "T00:00:00.000Z";

function createInput(
  request: Extract<LiaTaskCommand, { operationId: "lia_tasks_create_task_v1" }>,
): CreateTaskInput {
  const p = request.body.payload;
  return {
    title: p.title,
    description: p.description,
    status: p.status,
    priority: p.priority,
    userId: p.assignee_id ?? undefined,
    startDate: instant(p.start_date) ?? undefined,
    dueDate: instant(p.due_date) ?? undefined,
  };
}
function patchInput(
  request: Extract<LiaTaskCommand, { operationId: "lia_tasks_patch_task_v1" }>,
): TaskFieldPatch {
  const p = request.body.payload;
  return {
    ...(p.title !== undefined ? { title: p.title } : {}),
    ...(p.description !== undefined ? { description: p.description } : {}),
    ...(p.status !== undefined ? { status: p.status } : {}),
    ...(p.priority !== undefined ? { priority: p.priority } : {}),
    ...(p.assignee_id !== undefined ? { userId: p.assignee_id } : {}),
    ...(p.start_date !== undefined ? { startDate: instant(p.start_date) } : {}),
    ...(p.due_date !== undefined ? { dueDate: instant(p.due_date) } : {}),
    ...(p.position !== undefined ? { position: p.position } : {}),
  };
}

/** One factory per runtime/replica is sufficient; durable state lives in PG. */
export function createLiaTaskCoordinator(
  connect: LiaTaskConnectionFactory,
  effects: LiaTaskCommandEffects = {},
  telemetry?: NativeTaskTelemetry,
) {
  return async (request: SupportedRequest): Promise<LiaTaskCommandResult> => {
    // A runtime adapter must select one of the six implemented operations.
    if (
      ![
        "lia_tasks_create_task_v1",
        "lia_tasks_patch_task_v1",
        "lia_tasks_read_task_v1",
        "lia_tasks_read_command_v1",
        "lia_tasks_read_board_v1",
        "lia_tasks_read_activity_v1",
      ].includes(request.operationId)
    )
      throw new LiaTaskFailure("invalid_request");
    let observation = new NativeTaskOperation();
    try {
      observation = telemetry?.transaction({ operationId: request.operationId,
        access: request.authority.access, credentialKind: request.authority.credential_kind,
        traceparent: request.authority.traceparent, requestId: request.authority.request_id,
      }) ?? observation;
    } catch { /* An observation failure cannot prevent the original runner. */ }
    try {
    const completed = await runLiaTaskTransaction(
      connect,
      request,
      async (scope) => {
        const release = observation.bind(scope.transaction);
        try {
        let context: Readonly<TaskerAuthorizationContext>;
        try {
          context = await currentAuthority(scope, request, observation);
        } catch (error) {
          if (error instanceof LiaTaskFailure) observation.actorDenied(error.code);
          throw error;
        }
        const service = new DrizzleTaskService(scope.database);
        if (request.operationId === "lia_tasks_read_board_v1") {
          const q = request.body.query;
          const sortBy = {
            created_at: "createdAt",
            priority: "priority",
            due_date: "dueDate",
            position: "position",
            title: "title",
            number: "number",
          } as const;
          const board = await service.listProjectTasksInTransaction(
            scope.transaction,
            context,
            {
              page: q.page,
              limit: q.limit,
              status: q.status,
              priority: q.priority,
              assigneeId: q.assignee_id,
              dueAfter: q.due_after,
              dueBefore: q.due_before,
              includeDescription: q.include_description,
              sortBy: sortBy[q.sort_by],
              sortOrder: q.sort_order,
            },
            scope.beforeWrite,
          );
          scope.guard();
          return {
            reply: Object.freeze({
              status: 200 as const,
              result: projectLiaTaskBoard(
                board,
                context,
                q.include_description,
              ),
            }),
          };
        }
        if (request.operationId === "lia_tasks_read_activity_v1") {
          if (!(await taskStillInScope(scope, context, request.body.task_id)))
            throw new LiaTaskFailure("resource_not_found");
          const activity = await new DrizzleActivityService(
            scope.database,
          ).listActivitiesInTransaction(
            scope.transaction,
            context,
            request.body.task_id,
            request.body.query,
          );
          scope.guard();
          return {
            reply: Object.freeze({
              status: 200 as const,
              result: projectLiaTaskActivity(activity, {
                taskId: request.body.task_id,
              }),
            }),
          };
        }
        const readDetail = async (taskId: string) =>
          projectLiaTaskDetail(
            await service.getTaskInTransaction(
              scope.transaction,
              context,
              taskId,
            ),
            { taskId, projectPublicId: context.projectPublicId },
          );
        if (request.operationId === "lia_tasks_read_task_v1") {
          if (!(await taskStillInScope(scope, context, request.body.task_id)))
            throw new LiaTaskFailure("resource_not_found");
          const result = await readDetail(request.body.task_id);
          return { reply: Object.freeze({ status: 200 as const, result }) };
        }
        const key = keyFor(context, request.body.command_id);
        if (request.operationId === "lia_tasks_read_command_v1") {
          let receipt = await readTaskCommandReceipt(
            scope.transaction,
            key,
            context.projectPublicId,
          );
          scope.guard();
          if (!receipt) {
            const otherActor = await otherActorHasTaskCommand(
              scope.transaction,
              key,
            );
            scope.guard();
            if (otherActor) throw new LiaTaskFailure("resource_not_found");
            const result: LiaTaskCommandLookup = Object.freeze({
              command_id: key.commandId,
              state: "not_observed",
              retry_after_ms: 1000,
            });
            return { reply: Object.freeze({ status: 200 as const, result }) };
          }
          const visible = await taskStillInScope(
            scope,
            context,
            receipt.targetTaskId,
          );
          // Refresh after the task-row wait; cleanup may also have cleared JSON.
          receipt = await readTaskCommandReceipt(
            scope.transaction,
            key,
            context.projectPublicId,
          );
          scope.guard();
          if (!receipt) throw new LiaTaskFailure("task_internal_error");
          const response = visible ? receipt.response : null;
          const result: LiaTaskCommandLookup = Object.freeze({
            command_id: key.commandId,
            state: "committed",
            operation_id: receipt.operationId,
            task_id: receipt.targetTaskId,
            committed_at: receipt.committedAt,
            http_status: receipt.httpStatus,
            response,
            response_expired: response === null,
          });
          return { reply: Object.freeze({ status: 200 as const, result }) };
        }
        await observedLock(observation, () => acquireTaskCommandLock(scope.transaction, key));
        scope.guard();
        let receipt = await readTaskCommandReceipt(
          scope.transaction,
          key,
          context.projectPublicId,
          true,
        );
        scope.guard();
        if (receipt) {
          if (
            receipt.requestSha256 !== request.logicalRequestSha256 ||
            receipt.operationId !== request.operationId
          )
            throw new LiaTaskFailure("idempotency_conflict");
          if (!(await taskStillInScope(scope, context, receipt.targetTaskId)))
            throw new LiaTaskFailure("resource_not_found");
          receipt = await readTaskCommandReceipt(
            scope.transaction,
            key,
            context.projectPublicId,
            true,
          );
          scope.guard();
          if (!receipt) throw new LiaTaskFailure("task_internal_error");
          if (receipt.response === null)
            throw new LiaTaskFailure(
              "command_result_expired",
              "committed",
              receipt.targetTaskId,
            );
          return {
            reply: Object.freeze({
              status: receipt.httpStatus,
              result: receipt.response,
              commandId: key.commandId,
              replayed: true,
            }),
          };
        }
        scope.guard();
        const mutation: TaskWriteResult =
          request.operationId === "lia_tasks_create_task_v1"
            ? await service.createTaskInTransaction(
                scope.transaction,
                context,
                createInput(request),
                scope.beforeWrite,
              )
            : await service.patchTaskInTransaction(
                scope.transaction,
                context,
                request.body.task_id,
                patchInput(request),
                scope.beforeWrite,
              );
        const response = await readDetail(mutation.task.id);
        scope.beforeWrite();
        const status =
          request.operationId === "lia_tasks_create_task_v1" ? 201 : 200;
        receipt = await insertTaskCommandReceipt(
          scope.transaction,
          key,
          context.projectPublicId,
          {
            operationId: request.operationId,
            requestSha256: request.logicalRequestSha256,
            targetTaskId: mutation.task.id,
            credentialKind: request.authority.credential_kind,
            credentialId: request.authority.credential_id,
            initialRequestId: request.authority.request_id,
            httpStatus: status,
            activityIds: mutation.activityIds,
            response,
          },
        );
        return {
          reply: Object.freeze({
            status,
            result: response,
            commandId: key.commandId,
            replayed: false,
          }),
          context,
          mutation,
          receipt,
        };
        } finally { release(); }
      },
    );
    observation.complete(completed.reply.status,
      "replayed" in completed.reply && completed.reply.replayed === true);
    // No awaited effects or effects in a transaction callback: unknown/rollback
    // cannot publish success, and a replay never emits duplicates.
    if (completed.receipt && completed.mutation && completed.context) {
      const { receipt, mutation, context } = completed;
      if (mutation.changed)
        runTaskerBestEffort(() =>
          effects.onTaskChanged?.(
            Object.freeze({ context, taskId: receipt.targetTaskId }),
          ),
        );
      if (mutation.notificationRecipientIds.length)
        runTaskerBestEffort(() =>
          effects.onNotificationsCreated?.(
            Object.freeze({
              organizationPublicId: context.organizationPublicId,
              projectPublicId: context.projectPublicId,
              recipientUserIds: Object.freeze([
                ...mutation.notificationRecipientIds,
              ]),
            }),
          ),
        );
      runTaskerBestEffort(() =>
        effects.onCommittedAudit?.(
          Object.freeze({
            event: "lia.tasks.command.committed",
            requestId: receipt.initialRequestId,
            commandId: receipt.commandId,
            actorUserId: receipt.actorUserId,
            credentialKind: receipt.credentialKind,
            credentialId: receipt.credentialId,
            organizationId: context.organizationInternalId,
            projectId: receipt.projectId,
            operationId: receipt.operationId,
            taskId: receipt.targetTaskId,
            activityIds: receipt.activityIds,
            outcome: "committed",
          }),
        ),
      );
    }
    return completed.reply;
    } catch (error) {
      observation.failure(error);
      throw error;
    } finally {
      // The runner can settle its deadline before set_config/helper callbacks.
      // Retire here too, so late callbacks cannot bind or publish observations.
      observation.retire();
    }
  };
}
