import {
  taskerClientFetch,
  type TaskerRequestClient,
} from "../../../adapters/tasker-client";
import type { ProjectTaskScope } from "../../lib/project-task-query";
import { decodeProjectTaskResponse } from "../../lib/project-task-response";

async function updateTaskStatus<
  TTask extends { projectId: string; status: string },
>(
  taskId: string,
  task: TTask,
  scope: ProjectTaskScope,
  signal?: AbortSignal,
  client?: TaskerRequestClient,
) {
  if (task.projectId !== scope.projectPublicId) {
    throw new Error("Task mutation project does not match the mounted Tasker scope.");
  }

  const response = await taskerClientFetch(
    client,
    `task/status/${encodeURIComponent(taskId)}`,
    {
      body: JSON.stringify({ status: task.status }),
      headers: { "Content-Type": "application/json" },
      method: "PUT",
      signal,
    },
    scope,
  );
  if (!response.ok) {
    throw new Error(`Failed to update task status: ${response.status}`);
  }

  return decodeProjectTaskResponse(await response.json(), {
    scope,
    status: task.status,
    taskId,
  });
}

export default updateTaskStatus;
