import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getLabelsByTask from "@/fetchers/label/get-labels-by-task";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import { decodeProjectLabels } from "../../../lib/project-label-response";

function useGetLabelsByTask(taskId: string) {
  const { workspaceId, projectId } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  });
  return useQuery({
    queryKey: ["labels", taskId],
    queryFn: async () =>
      decodeProjectLabels(
        await withTaskerClient(taskerClient, () =>
          getLabelsByTask({ taskId }),
        ),
        { workspaceId, taskId },
      ),
    refetchOnMount: true,
    enabled: Boolean(workspaceId && projectId && taskId),
  });
}

export default useGetLabelsByTask;
