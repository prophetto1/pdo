// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import { getPendingInvitations } from "@/fetchers/invitation/get-pending-invitations";
import { authClient } from "@/lib/auth-client";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

export function usePendingInvitations() {
  const { data: session } = authClient.useSession();
  const {
    workspaceId: mountedWorkspaceId,
    projectId: mountedProjectId,
  } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: mountedWorkspaceId,
    projectPublicId: mountedProjectId,
  });

  return useQuery({
    queryKey: ["invitations", "pending", session?.user?.email],
    queryFn: () =>
      withTaskerClient(taskerClient, () => getPendingInvitations()),
    enabled: !!session?.user?.email,
    refetchInterval: 60000,
  });
}
