// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getProjects from "@/fetchers/project/get-projects";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

function useGetProjects({ workspaceId }: { workspaceId: string }) {
  const {
    workspaceId: mountedWorkspaceId,
    projectId: mountedProjectId,
  } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: mountedWorkspaceId,
    projectPublicId: mountedProjectId,
  });
  const scopeMatches = workspaceId === mountedWorkspaceId;

  return useQuery({
    queryFn: () => {
      if (!scopeMatches) {
        throw new Error(
          "Project list workspace does not match the mounted Tasker scope.",
        );
      }
      return withTaskerClient(taskerClient, () =>
        getProjects({ workspaceId }),
      );
    },
    queryKey: ["projects", workspaceId],
    enabled: !!workspaceId && scopeMatches,
  });
}

export default useGetProjects;
