// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../../../adapters/tasker-auth";

type GetWorkspaceUsersRequest = {
  workspaceId?: string;
  limit?: number;
  offset?: number;
  sortBy?: string;
  sortDirection?: "asc" | "desc";
  filterField?: string;
  filterOperator?: "eq" | "ne" | "gt" | "gte" | "lt" | "lte" | "contains";
  filterValue?: string;
};

function useGetWorkspaceUsers({
  workspaceId,
  limit,
  offset,
  sortBy,
  sortDirection,
  filterField,
  filterOperator,
  filterValue,
}: GetWorkspaceUsersRequest) {
  const { members, organization } = useAuth();

  return useQuery({
    queryKey: [
      "workspace-users",
      workspaceId,
      limit,
      offset,
      sortBy,
      sortDirection,
      filterField,
      filterOperator,
      filterValue,
    ],
    enabled: Boolean(workspaceId),
    queryFn: async () => {
      if (!organization || organization.id !== workspaceId) {
        throw new Error(
          "Tasker workspace users do not match the mounted organization scope.",
        );
      }
      return members;
    },
  });
}

export default useGetWorkspaceUsers;
