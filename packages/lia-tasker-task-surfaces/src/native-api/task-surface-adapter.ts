import type {
  NativeTaskActivity,
  NativeTaskActivityCollection,
  NativeTaskBoard,
  NativeTaskCommandState,
  NativeTaskCommandOptions,
  NativeTaskCreateIntent,
  NativeTaskDetail,
  NativeTaskOperation,
  NativeTaskPatchIntent,
  NativeTaskQuery,
  NativeTaskSaveReceipt,
  NativeTaskSummary,
  NativeTaskSurface,
} from "../adapters/native-task-surface";
import { TaskApiError } from "./task-api-client";
import type {
  TaskActivityCollection,
  TaskBoardCollection,
} from "./task-api-collections";
import {
  captureTaskInput,
  isRecord,
  type TaskActivity,
  type TaskDetail,
  type TaskMutationOperation,
  type TaskPatch,
  type TaskSummary,
} from "./task-api-validation";
import {
  captureTaskCommandOptions,
  type TaskCommandOptions,
  type TaskCommandResolution,
  type TaskCommandView,
} from "./task-command-recovery";
import type { NativeTaskScopeBinding } from "./task-query-host";

const operations = Object.freeze({
  create: "lia_tasks_create_task_v1",
  patch: "lia_tasks_patch_task_v1",
} satisfies Record<NativeTaskOperation, TaskMutationOperation>);

function operationId(operation: NativeTaskOperation): TaskMutationOperation {
  if (!Object.hasOwn(operations, operation))
    throw new TaskApiError("invalid_input", "not_sent");
  return operations[operation];
}
function operationKind(operation: TaskMutationOperation): NativeTaskOperation {
  return operation === operations.create ? "create" : "patch";
}

/** Copy before freezing: neither a caller nor a presentation consumer owns raw query data. */
function detached<T>(value: T): T {
  const copy = structuredClone(value);
  const freeze = (node: unknown) => {
    if (!node || typeof node !== "object" || Object.isFrozen(node)) return;
    Object.freeze(node);
    for (const child of Object.values(node)) freeze(child);
  };
  freeze(copy);
  return copy;
}

function taskSummary(task: TaskSummary): NativeTaskSummary {
  return {
    id: task.id,
    projectId: task.project_id,
    title: task.title,
    number: task.number,
    position: task.position,
    status: task.status,
    priority: task.priority,
    description: task.description,
    descriptionIncluded: task.description_included,
    startDate: task.start_date,
    dueDate: task.due_date,
    createdAt: task.created_at,
    userId: task.assignee_id,
    assigneeId: task.assignee_id,
    assigneeName: task.assignee_name,
    assigneeImage: task.assignee_image,
    parentTaskId: task.parent_task_id,
    subtaskDepth: task.subtask_depth,
    labels: task.labels,
    externalLinks: task.external_links.map((link) => ({
      id: link.id,
      taskId: link.task_id,
      integrationId: link.integration_id,
      resourceType: link.resource_type,
      externalId: link.external_id,
      url: link.url,
      title: link.title,
      metadata: link.metadata,
    })),
  };
}
function taskDetail(task: TaskDetail): NativeTaskDetail {
  return detached({
    ...taskSummary(task),
    descriptionIncluded: task.description_included,
    descendantCount: task.descendant_count,
  });
}
function board(collection: TaskBoardCollection): NativeTaskBoard {
  const data = collection.data;
  return detached({
    id: data.id,
    workspaceId: data.organization_public_id,
    name: data.name,
    description: data.description,
    slug: data.task_key,
    columns: data.columns.map((column) => ({
      id: column.id,
      slug: column.slug,
      name: column.name,
      icon: column.icon,
      isFinal: column.is_final,
      tasks: column.tasks.map(taskSummary),
    })),
    plannedTasks: data.planned_tasks.map(taskSummary),
    archivedTasks: data.archived_tasks.map(taskSummary),
    unmappedTasks: data.unmapped_tasks.map(taskSummary),
    total: collection.total,
  });
}
function activityItem(item: TaskActivity): NativeTaskActivity {
  return {
    id: item.id,
    taskId: item.task_id,
    type: item.type,
    userId: item.actor_user_id,
    content: item.content,
    eventData: item.event_data,
    externalUserName: item.external_user_name,
    externalUserAvatar: item.external_user_avatar,
    externalSource: item.external_source,
    externalUrl: item.external_url,
    createdAt: item.created_at,
  };
}
function activities(
  collection: TaskActivityCollection,
): NativeTaskActivityCollection {
  return detached({
    items: collection.items.map(activityItem),
    total: collection.total,
  });
}

const intentNames = Object.freeze({
  title: "title",
  description: "description",
  status: "status",
  priority: "priority",
  assigneeId: "assignee_id",
  startDate: "start_date",
  dueDate: "due_date",
  position: "position",
} satisfies Record<keyof NativeTaskPatchIntent, keyof TaskPatch>);

function translateIntent(value: unknown, kind: NativeTaskOperation) {
  if (!isRecord(value)) throw new TaskApiError("invalid_input", "not_sent");
  const translated: Record<string, unknown> = Object.create(null);
  for (const key of Reflect.ownKeys(value)) {
    if (
      typeof key !== "string" ||
      !Object.hasOwn(intentNames, key) ||
      (kind === "create" && key === "position")
    )
      throw new TaskApiError("invalid_input", "not_sent");
    const descriptor = Object.getOwnPropertyDescriptor(value, key);
    if (!descriptor || !descriptor.enumerable || !("value" in descriptor))
      throw new TaskApiError("invalid_input", "not_sent");
    translated[intentNames[key as keyof typeof intentNames]] = descriptor.value;
  }
  return translated;
}

function receipt(value: TaskCommandResolution): NativeTaskSaveReceipt {
  return Object.freeze({
    operation: operationKind(value.operation),
    commandId: value.commandId,
    taskId: value.taskId,
  });
}

function commandOptions(
  options?: NativeTaskCommandOptions,
): TaskCommandOptions {
  const captured = captureTaskCommandOptions(options);
  return Object.freeze({
    isCurrent: captured.isCurrent,
    onCommand: captured.onCommand
      ? (value) =>
          captured.onCommand!(
            Object.freeze({
              operation: operationKind(value.operation),
              commandId: value.commandId,
              taskId: value.taskId,
            }),
          )
      : undefined,
  });
}

function presentationQuery<T, P>(
  raw: NativeTaskQuery<T>,
  map: (value: T) => P,
): NativeTaskQuery<P> {
  return Object.freeze({
    queryKey: Object.freeze([...raw.queryKey, "surface", 1]),
    queryFn: async (context: { signal?: AbortSignal }) =>
      map(await raw.queryFn(context)),
    retry: false,
  });
}

/** No ownership acquisition or I/O. The committed React host supplies its existing lease. */
export function createNativeTaskSurface(
  binding: NativeTaskScopeBinding,
): NativeTaskSurface {
  const readers = binding.queries;
  const commands = binding.commands;
  const states = new WeakMap<TaskCommandView, NativeTaskCommandState>();
  function commandState(view: TaskCommandView | null) {
    if (!view) return null;
    let state = states.get(view);
    if (!state) {
      state = Object.freeze({
        ...view,
        operation: operationKind(view.operation),
      });
      states.set(view, state);
    }
    return state;
  }
  return Object.freeze({
    scope: Object.freeze({ ...binding.scope }),
    identity: JSON.stringify(readers.prefix),
    isCurrent: commands.isCurrent,
    refreshReads: binding.refreshReads,
    queries: Object.freeze({
      board: () => presentationQuery(readers.board(), board),
      task: (taskId: string) =>
        presentationQuery(readers.task(taskId), taskDetail),
      activity: (taskId: string) =>
        presentationQuery(readers.activity(taskId), activities),
    }),
    commands: Object.freeze({
      async create(
        intent: NativeTaskCreateIntent,
        options?: NativeTaskCommandOptions,
      ) {
        const captured = commandOptions(options);
        let payload;
        try {
          payload = captureTaskInput(
            "create",
            translateIntent(intent, "create"),
          );
        } catch {
          throw new TaskApiError("invalid_input", "not_sent");
        }
        return receipt(await commands.create(payload, captured));
      },
      async patch(
        taskId: string,
        intent: NativeTaskPatchIntent,
        options?: NativeTaskCommandOptions,
      ) {
        const captured = commandOptions(options);
        let payload;
        try {
          payload = captureTaskInput("patch", translateIntent(intent, "patch"));
        } catch {
          throw new TaskApiError("invalid_input", "not_sent");
        }
        return receipt(await commands.patch(taskId, payload, captured));
      },
      getSnapshot: (operation: NativeTaskOperation) =>
        commandState(commands.getSnapshot(operationId(operation))),
      subscribe: (listener: () => void) => commands.subscribe(listener),
      onResolved: (listener: (value: NativeTaskSaveReceipt) => void) =>
        commands.onResolved((value) => listener(receipt(value))),
      check: async (operation: NativeTaskOperation, commandId: string) =>
        commandState(await commands.check(operationId(operation), commandId)),
      retry: async (operation: NativeTaskOperation, commandId: string) =>
        receipt(await commands.retry(operationId(operation), commandId)),
      abandon: (operation: NativeTaskOperation, commandId: string) =>
        commands.abandon(operationId(operation), commandId),
    }),
  });
}
