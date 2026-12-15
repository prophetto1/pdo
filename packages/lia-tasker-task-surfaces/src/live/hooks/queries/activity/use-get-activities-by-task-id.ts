// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getActivitesByTaskId from "@/fetchers/activity/get-activites-by-task-id";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import { useNativeTaskSurface } from "../../../../adapters/native-task-context";

function useGetActivitiesByTaskId(taskId: string) {
  const { workspaceId, projectId } = useParams();
  const native = useNativeTaskSurface({
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  });
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  });

  const nativeQuery = native && taskId ? native.queries.activity(taskId) : null;
  return useQuery({
    queryKey: native
      ? (nativeQuery?.queryKey ?? [
          ...native.queries.board().queryKey,
          "unselected-activity",
        ])
      : ["activities", taskId],
    queryFn: ({ signal }) => {
      if (native) {
        if (!nativeQuery)
          throw new Error("Select a task before reading activity.");
        return nativeQuery.queryFn({ signal });
      }
      return withTaskerClient(taskerClient, () =>
        getActivitesByTaskId({ taskId }),
      );
    },
    // Select is observer-local: the native cache retains its collection envelope.
    ...(native
      ? {
          retry: false,
          structuralSharing: false,
          select: (value) => value.items,
        }
      : {}),
    enabled: Boolean(taskId),
  });
}

export default useGetActivitiesByTaskId;
