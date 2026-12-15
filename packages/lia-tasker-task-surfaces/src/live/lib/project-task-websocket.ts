import {
  windowId,
  type TaskerRequestClient,
  type TaskerRequestScope,
} from "../../adapters/tasker-client";

const taskerSocketEventTypes = new Set([
  "TASK_UPDATED",
  "TASK_CREATED",
  "TASK_DELETED",
  "TASK_LABEL_UPDATED",
  "TASK_MOVED",
  "TASK_RELATION_UPDATED",
  "COMMENT_UPDATED",
]);

export type TaskerSocketMessage = {
  type: string;
  projectId: string;
  taskId?: string;
  sourceTaskId?: string;
  targetTaskId?: string;
};

const nonEmptyString = (value: unknown): string | null =>
  typeof value === "string" && value.length > 0 ? value : null;

export function getWsUrl(
  projectId: string,
  taskerClient: TaskerRequestClient,
): string {
  const scope = taskerClient.scope;
  if (!scope.organizationPublicId || !scope.projectPublicId) {
    throw new Error("Tasker WebSocket scope is incomplete.");
  }
  if (projectId !== scope.projectPublicId) {
    throw new Error(
      "Tasker WebSocket project does not match the mounted Tasker scope.",
    );
  }
  const base = taskerClient.getApiUrl("ws");
  const wsBase = base.replace(/^http/, "ws");
  const query = new URLSearchParams({ windowId, organization: scope.organizationPublicId });
  return `${wsBase}/${encodeURIComponent(scope.projectPublicId)}?${query}`;
}

export function decodeTaskerSocketMessage(
  raw: unknown,
  scope: TaskerRequestScope,
): TaskerSocketMessage | null {
  if (!scope.organizationPublicId || !scope.projectPublicId) return null;
  if (typeof raw !== "string") return null;

  let parsed: unknown;
  try {
    parsed = JSON.parse(raw) as unknown;
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return null;
  }

  const record = parsed as Record<string, unknown>;
  const type = nonEmptyString(record.type);
  const projectId = nonEmptyString(record.projectId);
  if (
    !type ||
    !taskerSocketEventTypes.has(type) ||
    projectId !== scope.projectPublicId
  ) {
    return null;
  }

  const taskId = nonEmptyString(record.taskId);
  const sourceTaskId = nonEmptyString(record.sourceTaskId);
  const targetTaskId = nonEmptyString(record.targetTaskId);
  if (type === "TASK_RELATION_UPDATED") {
    if (!taskId || !sourceTaskId || !targetTaskId) return null;
  } else if (!taskId) {
    return null;
  }

  return {
    type,
    projectId,
    ...(taskId ? { taskId } : {}),
    ...(sourceTaskId ? { sourceTaskId } : {}),
    ...(targetTaskId ? { targetTaskId } : {}),
  };
}
