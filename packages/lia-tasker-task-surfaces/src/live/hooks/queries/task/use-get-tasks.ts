import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import { useNativeTaskSurface } from "../../../../adapters/native-task-context";
import type { NativeTaskBoard } from "../../../../adapters/native-task-surface";
import type { ProjectWithTasks } from "../../../../../donor/apps/web/src/types/project";
import getTasks from "../../../fetchers/task/get-tasks";
import {
  projectTaskQueryKey,
  type ProjectTaskScope,
} from "../../../lib/project-task-query";

export function useGetTasks(projectId: string) {
  const taskerClient = useTaskerClient();
  const { workspaceId, projectId: mountedProjectId } = useParams();
  const scope: ProjectTaskScope = {
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  };
  const native = useNativeTaskSurface(scope);
  const scopeMatches =
    Boolean(workspaceId) &&
    Boolean(projectId) &&
    mountedProjectId === projectId;

  if (native && !scopeMatches) {
    throw new Error("Native task read does not match the mounted Lia scope.");
  }

  const nativeQuery = native?.queries.board();
  return useQuery<NativeTaskBoard | ProjectWithTasks>({
    queryKey: nativeQuery?.queryKey ?? projectTaskQueryKey(scope),
    queryFn: ({ signal }) => {
      if (!scopeMatches) {
        throw new Error(
          "Task query project does not match the mounted Tasker scope.",
        );
      }
      return nativeQuery
        ? nativeQuery.queryFn({ signal })
        : getTasks(projectId, scope, signal, taskerClient);
    },
    ...(nativeQuery
      ? { retry: false as const, structuralSharing: false as const }
      : {}),
    refetchInterval: nativeQuery ? false : 30000,
    enabled: scopeMatches,
  });
}
