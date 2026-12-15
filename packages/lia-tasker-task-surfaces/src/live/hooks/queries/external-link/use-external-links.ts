// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getExternalLinks from "@/fetchers/external-link/get-external-links";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

function useExternalLinks(taskId: string) {
  const { workspaceId, projectId } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  });

  return useQuery({
    queryKey: ["external-links", taskId],
    queryFn: () =>
      withTaskerClient(taskerClient, () => getExternalLinks(taskId)),
    enabled: !!taskId,
  });
}

export default useExternalLinks;
