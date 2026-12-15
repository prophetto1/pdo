// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import { useAuth } from "../../../../adapters/tasker-auth";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

export function useGetActiveWorkspaceUsers(workspaceId: string) {
  const { projectId } = useParams();
  useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: projectId,
  });
  const { members, organization } = useAuth();
  const scopeMatches = organization?.id === workspaceId;

  return useQuery({
    queryKey: ["active-workspace-users", workspaceId],
    queryFn: async () => {
      if (!scopeMatches) {
        throw new Error(
          "Tasker workspace users do not match the mounted organization scope.",
        );
      }
      return { members, total: members.length };
    },
    enabled: Boolean(workspaceId && projectId && scopeMatches),
  });
}
