// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import globalSearch from "@/fetchers/search/global-search";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

type SearchParams = {
  q: string;
  type?:
    | "all"
    | "tasks"
    | "projects"
    | "workspaces"
    | "comments"
    | "activities";
  workspaceId?: string;
  projectId?: string;
  limit?: number;
};

function useGlobalSearch(params: SearchParams) {
  const {
    workspaceId: mountedWorkspaceId,
    projectId: mountedProjectId,
  } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: mountedWorkspaceId,
    projectPublicId: mountedProjectId,
  });
  const scopeMatches =
    (!params.workspaceId || params.workspaceId === mountedWorkspaceId) &&
    (!params.projectId || params.projectId === mountedProjectId);

  return useQuery({
    queryKey: ["search", params],
    queryFn: () => {
      if (!scopeMatches) {
        throw new Error(
          "Global search filters do not match the mounted Tasker scope.",
        );
      }
      return withTaskerClient(taskerClient, () => globalSearch(params));
    },
    enabled: !!params.q && params.q.length >= 1 && scopeMatches,
    staleTime: 1000 * 30, // 30 seconds
  });
}

export default useGlobalSearch;
