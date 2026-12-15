import {
  taskerClientFetch,
  type TaskerRequestClient,
} from "../../../adapters/tasker-client";
import {
  projectTaskSnapshotMatchesScope,
  type ProjectTaskScope,
} from "../../lib/project-task-query";
import { decodeProjectTaskBoardResponse } from "../../lib/project-task-response";

async function getTasks(
  projectId: string,
  scope: ProjectTaskScope,
  signal?: AbortSignal,
  client?: TaskerRequestClient,
) {
  if (projectId !== scope.projectPublicId) {
    throw new Error("Task query project does not match the mounted Tasker scope.");
  }

  const response = await taskerClientFetch(
    client,
    `task/tasks/${encodeURIComponent(projectId)}?includeDescription=false`,
    { signal },
    scope,
  );

  if (!response.ok) {
    const error = await response.text();
    throw new Error(error);
  }

  const json = await response.json();
  if (!projectTaskSnapshotMatchesScope(json?.data, scope)) {
    throw new Error(
      "Task query response does not match the mounted Tasker scope.",
    );
  }
  return decodeProjectTaskBoardResponse(json, scope);
}

export default getTasks;
