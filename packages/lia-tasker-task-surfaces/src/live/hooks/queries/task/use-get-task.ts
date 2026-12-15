// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getTask from "@/fetchers/task/get-task";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useNativeTaskSurface } from "../../../../adapters/native-task-context";

function useGetTask(taskId: string) {
  const { workspaceId, projectId: mountedProjectId } = useParams();
  const native = useNativeTaskSurface({
    organizationPublicId: workspaceId,
    projectPublicId: mountedProjectId,
  });
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: mountedProjectId,
  });

  const nativeQuery = native && taskId ? native.queries.task(taskId) : null;
  return useQuery({
    queryKey: native
      ? (nativeQuery?.queryKey ?? [
          ...native.queries.board().queryKey,
          "unselected-task",
        ])
      : ["task", taskId],
    queryFn: ({ signal }) => {
      if (native) {
        if (!nativeQuery) throw new Error("Select a task before reading it.");
        return nativeQuery.queryFn({ signal });
      }
      return withTaskerClient(taskerClient, () => getTask(taskId));
    },
    ...(native ? { retry: false, structuralSharing: false } : {}),
    enabled: Boolean(taskId),
    refetchOnMount: "always",
    staleTime: 0,
  });
}

export default useGetTask;
