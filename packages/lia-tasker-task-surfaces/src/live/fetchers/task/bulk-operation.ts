import {
  taskerClientFetch,
  type TaskerRequestClient,
} from "../../../adapters/tasker-client";
import type { ProjectTaskScope } from "../../lib/project-task-query";
import { decodeBulkOperationResponse } from "../../lib/project-task-response";

export type BulkOperationPayload = {
  operation:
    | "updateStatus"
    | "updatePriority"
    | "updateAssignee"
    | "delete"
    | "addLabel"
    | "removeLabel"
    | "updateDueDate";
  taskIds: string[];
  value?: string | null;
};

export type BulkOperationResult = {
  success: true;
  updatedCount: number;
};

export async function bulkOperation(
  payload: BulkOperationPayload,
  scope: ProjectTaskScope,
  signal?: AbortSignal,
  client?: TaskerRequestClient,
): Promise<BulkOperationResult> {
  if (!scope.organizationPublicId || !scope.projectPublicId) {
    throw new Error("Bulk task mutation does not match the mounted Tasker scope.");
  }

  const response = await taskerClientFetch(
    client,
    "task/bulk",
    {
      body: JSON.stringify(payload),
      headers: { "Content-Type": "application/json" },
      method: "PATCH",
      signal,
    },
    scope,
  );
  if (!response.ok) {
    const error = await response.text();
    throw new Error(error || `Bulk operation failed: ${response.status}`);
  }

  return decodeBulkOperationResponse(
    await response.json(),
    new Set(payload.taskIds).size,
  );
}
