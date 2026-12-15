// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getGiteaIntegration from "@/fetchers/gitea-integration/get-gitea-integration";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

function useGetGiteaIntegration(projectId: string) {
  const {
    workspaceId: mountedWorkspaceId,
    projectId: mountedProjectId,
  } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: mountedWorkspaceId,
    projectPublicId: mountedProjectId,
  });
  const scopeMatches = projectId === mountedProjectId;

  return useQuery({
    queryKey: ["gitea-integration", projectId],
    queryFn: () => {
      if (!scopeMatches) {
        throw new Error(
          "Gitea integration project does not match the mounted Tasker scope.",
        );
      }
      return withTaskerClient(taskerClient, () =>
        getGiteaIntegration(projectId),
      );
    },
    enabled: !!projectId && scopeMatches,
  });
}

export default useGetGiteaIntegration;
