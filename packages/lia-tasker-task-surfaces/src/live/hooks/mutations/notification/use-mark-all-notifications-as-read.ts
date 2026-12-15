// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import markAllNotificationsAsRead from "@/fetchers/notification/mark-all-notifications-as-read";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

function useMarkAllNotificationsAsRead() {
  const queryClient = useQueryClient();
  const {
    workspaceId: mountedWorkspaceId,
    projectId: mountedProjectId,
  } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: mountedWorkspaceId,
    projectPublicId: mountedProjectId,
  });

  return useMutation({
    mutationFn: () =>
      withTaskerClient(taskerClient, () => markAllNotificationsAsRead()),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["notifications"] });
    },
  });
}

export default useMarkAllNotificationsAsRead;
