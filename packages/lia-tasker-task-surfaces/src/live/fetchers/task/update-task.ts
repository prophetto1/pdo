import {
  taskerClientFetch,
  type TaskerRequestClient,
} from "../../../adapters/tasker-client";
import type { ProjectTaskScope } from "../../lib/project-task-query";
import { decodeProjectTaskResponse } from "../../lib/project-task-response";

type UpdatableTask = {
  description?: string | null;
  dueDate?: string | Date | null;
  position?: number | null;
  priority?: string | null;
  projectId: string;
  startDate?: string | Date | null;
  status: string;
  title: string;
  userId?: string | null;
};

async function updateTask<TTask extends UpdatableTask>(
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
    `task/${encodeURIComponent(taskId)}`,
    {
      body: JSON.stringify({
        userId: task.userId || "",
        title: task.title,
        description: task.description || "",
        status: task.status,
        priority: task.priority || "no-priority",
        startDate: task.startDate?.toString(),
        dueDate: task.dueDate?.toString(),
        position: task.position ?? 0,
        projectId: task.projectId,
      }),
      headers: { "Content-Type": "application/json" },
      method: "PUT",
      signal,
    },
    scope,
  );
  if (!response.ok) {
    throw new Error(`Failed to update task: ${response.status}`);
  }

  return decodeProjectTaskResponse(await response.json(), {
    scope,
    status: task.status,
    taskId,
  });
}

export default updateTask;
