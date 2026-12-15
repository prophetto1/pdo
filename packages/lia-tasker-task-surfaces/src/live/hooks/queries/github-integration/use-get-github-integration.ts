// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getGithubIntegration from "@/fetchers/github-integration/get-github-integration";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

function useGetGithubIntegration(projectId: string) {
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
    queryKey: ["github-integration", projectId],
    queryFn: () => {
      if (!scopeMatches) {
        throw new Error(
          "GitHub integration project does not match the mounted Tasker scope.",
        );
      }
      return withTaskerClient(taskerClient, () =>
        getGithubIntegration(projectId),
      );
    },
    enabled: !!projectId && scopeMatches,
  });
}

export default useGetGithubIntegration;
