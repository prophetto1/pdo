import type { ActivityService, ActivityView } from "../activity/routes.js";
import type { TaskerAuthorizationContext } from "../app.js";
import type { LabelService, LabelView } from "../label/routes.js";
import type { NotificationCreatedListener } from "../notification/service.js";
import type {
  TaskRelationService,
  TaskRelationView,
} from "../task-relation/routes.js";
import type {
  BulkTaskInput,
  TaskService,
  TaskView,
} from "../task/routes.js";
import type {
  TaskerRealtimePublisher,
  TaskerRealtimeScope,
} from "./hub.js";

type AsyncMethod = (...args: unknown[]) => Promise<unknown>;

function withMutationEvents<T extends object>(
  service: T,
  afterSuccess: (method: string, args: unknown[], result: unknown) => void,
): T {
  return new Proxy(service, {
    get(target, property, receiver) {
      const value = Reflect.get(target, property, receiver);
      if (typeof value !== "function") return value;
      return async (...args: unknown[]) => {
        const result = await (value as AsyncMethod).apply(target, args);
        try {
          afterSuccess(String(property), args, result);
        } catch {
          // The database commit is authoritative; realtime invalidation is best effort.
        }
        return result;
      };
    },
  });
}

const contextFrom = (args: unknown[]) =>
  args[0] as TaskerAuthorizationContext;

const scopeFrom = (
  context: TaskerAuthorizationContext,
  projectPublicId = context.projectPublicId,
): TaskerRealtimeScope => ({
  organizationPublicId: context.organizationPublicId,
  projectPublicId,
});

const taskMessage = (
  context: TaskerAuthorizationContext,
  type: string,
  taskId: string,
) => ({ type, projectId: context.projectPublicId, taskId });

export function createNotificationCreatedRealtimeListener(
  events: TaskerRealtimePublisher & {
    publishToUser(
      scope: TaskerRealtimeScope,
      userId: string,
      message: { type: string; projectId: string },
    ): void;
  },
): NotificationCreatedListener {
  return ({ organizationPublicId, projectPublicId, recipientUserIds }) => {
    for (const userId of new Set(recipientUserIds)) {
      try {
        events.publishToUser(
          { organizationPublicId, projectPublicId },
          userId,
          {
            type: "NOTIFICATION_CREATED",
            projectId: projectPublicId,
          },
        );
      } catch {
        // The persisted feed remains correct when an invalidation cannot be sent.
      }
    }
  };
}

export function withTaskRealtime(
  service: TaskService,
  events: TaskerRealtimePublisher,
): TaskService {
  return withMutationEvents(service, (method, args, result) => {
    const context = contextFrom(args);
    if (method === "moveTask") {
      const move = result as {
        destinationProjectId: string;
        movedTaskIds: string[];
      };
      for (const taskId of move.movedTaskIds ?? []) {
        events.publish(scopeFrom(context), {
          type: "TASK_DELETED",
          projectId: context.projectPublicId,
          taskId,
        });
        events.publish(scopeFrom(context, move.destinationProjectId), {
          type: "TASK_UPDATED",
          projectId: move.destinationProjectId,
          taskId,
        });
      }
      return;
    }
    if (method === "bulkUpdateTasks") {
      const input = args[1] as BulkTaskInput;
      const type =
        input.operation === "delete"
          ? "TASK_DELETED"
          : input.operation === "addLabel" || input.operation === "removeLabel"
            ? "TASK_LABEL_UPDATED"
            : "TASK_UPDATED";
      for (const taskId of input.taskIds) {
        events.publish(
          scopeFrom(context),
          taskMessage(context, type, taskId),
        );
      }
      return;
    }

    const task = result as TaskView;
    const type =
      method === "createTask"
        ? "TASK_CREATED"
        : method === "deleteTask"
          ? "TASK_DELETED"
          : method.startsWith("updateTask")
            ? "TASK_UPDATED"
            : null;
    if (type && task?.id) {
      events.publish(
        scopeFrom(context),
        taskMessage(context, type, task.id),
      );
    }
  });
}

export function withActivityRealtime(
  service: ActivityService,
  events: TaskerRealtimePublisher,
): ActivityService {
  return withMutationEvents(service, (method, args, result) => {
    if (
      method !== "createActivity" &&
      method !== "createComment" &&
      method !== "updateComment" &&
      method !== "deleteComment"
    ) {
      return;
    }
    const context = contextFrom(args);
    const activity = result as ActivityView;
    if (!activity?.taskId) return;
    events.publish(
      scopeFrom(context),
      taskMessage(
        context,
        activity.type === "comment" ? "COMMENT_UPDATED" : "TASK_UPDATED",
        activity.taskId,
      ),
    );
  });
}

export function withLabelRealtime(
  service: LabelService,
  events: TaskerRealtimePublisher,
): LabelService {
  return withMutationEvents(service, (method, args, result) => {
    if (
      method !== "createLabel" &&
      method !== "assignLabel" &&
      method !== "unassignLabel" &&
      method !== "updateLabel" &&
      method !== "deleteLabel"
    ) {
      return;
    }
    const context = contextFrom(args);
    const label = result as LabelView;
    if (!label?.taskId) return;
    events.publish(
      scopeFrom(context),
      taskMessage(context, "TASK_LABEL_UPDATED", label.taskId),
    );
  });
}

export function withTaskRelationRealtime(
  service: TaskRelationService,
  events: TaskerRealtimePublisher,
): TaskRelationService {
  return withMutationEvents(service, (method, args, result) => {
    if (method !== "createRelation" && method !== "deleteRelation") return;
    const context = contextFrom(args);
    const relation = result as TaskRelationView;
    if (!relation?.sourceTaskId || !relation.targetTaskId) return;
    events.publish(scopeFrom(context), {
      type: "TASK_RELATION_UPDATED",
      projectId: context.projectPublicId,
      taskId: relation.sourceTaskId,
      sourceTaskId: relation.sourceTaskId,
      targetTaskId: relation.targetTaskId,
    });
  });
}
