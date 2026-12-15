// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import markNotificationAsRead from "@/fetchers/notification/mark-notification-as-read";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

function useMarkNotificationAsRead() {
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
    mutationFn: (id: string) =>
      withTaskerClient(taskerClient, () => markNotificationAsRead(id)),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["notifications"] });
    },
  });
}

export default useMarkNotificationAsRead;
