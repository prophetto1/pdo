import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getLabelsByWorkspace from "@/fetchers/label/get-label-by-workspace";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import { decodeProjectLabels } from "../../../lib/project-label-response";

function useGetLabelsByWorkspace(workspaceId: string) {
  const { projectId } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  });
  return useQuery({
    enabled: Boolean(workspaceId && projectId),
    queryKey: ["labels", workspaceId],
    queryFn: async () =>
      decodeProjectLabels(
        await withTaskerClient(taskerClient, () =>
          getLabelsByWorkspace({ workspaceId }),
        ),
        { workspaceId },
      ),
  });
}

export default useGetLabelsByWorkspace;
