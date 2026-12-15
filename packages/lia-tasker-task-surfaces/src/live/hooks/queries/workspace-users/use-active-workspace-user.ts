// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "../../../../adapters/tasker-auth";

export const useGetActiveWorkspaceUser = () => {
  const { members, organization, user } = useAuth();

  return useQuery({
    queryKey: ["workspace-user", "active", organization?.id, user?.id],
    enabled: Boolean(organization?.id && user?.id),
    queryFn: async () =>
      members.find((member) => member.userId === user?.id) ?? null,
  });
};
