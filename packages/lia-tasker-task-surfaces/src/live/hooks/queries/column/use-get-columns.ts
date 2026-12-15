// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getColumns from "@/fetchers/column/get-columns";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

export function useGetColumns(projectId: string) {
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
    queryKey: ["columns", projectId],
    queryFn: () => {
      if (!scopeMatches) {
        throw new Error(
          "Column query project does not match the mounted Tasker scope.",
        );
      }
      return withTaskerClient(taskerClient, () => getColumns(projectId));
    },
    enabled: !!projectId && scopeMatches,
  });
}
