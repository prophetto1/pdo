// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import getNotifications from "@/fetchers/notification/get-notifications";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

function useGetNotifications() {
  const {
    workspaceId: mountedWorkspaceId,
    projectId: mountedProjectId,
  } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: mountedWorkspaceId,
    projectPublicId: mountedProjectId,
  });

  return useQuery({
    queryKey: ["notifications"],
    queryFn: () => withTaskerClient(taskerClient, () => getNotifications()),
  });
}

export default useGetNotifications;
