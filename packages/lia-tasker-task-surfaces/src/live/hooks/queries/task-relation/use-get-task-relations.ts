// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getTaskRelations from "@/fetchers/task-relation/get-task-relations";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

function useGetTaskRelations(taskId: string) {
  const { workspaceId, projectId } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  });

  return useQuery({
    queryKey: ["task-relations", taskId],
    queryFn: () =>
      withTaskerClient(taskerClient, () => getTaskRelations(taskId)),
    enabled: !!taskId,
  });
}

export default useGetTaskRelations;
