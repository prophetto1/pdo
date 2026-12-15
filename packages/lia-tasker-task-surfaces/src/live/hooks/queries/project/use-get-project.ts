// @ts-nocheck
import { useQuery } from "@tanstack/react-query";
import getProject from "@/fetchers/project/get-project";
import {
  useTaskerClient,
} from "../../../../adapters/tasker-client-context";
import { withTaskerClient } from "../../../../adapters/tasker-client";

function useGetProject({
  id,
  workspaceId,
}: {
  id: string;
  workspaceId: string;
}) {
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: id,
  });
  return useQuery({
    queryFn: () =>
      withTaskerClient(taskerClient, () => getProject({ id, workspaceId })),
    queryKey: ["projects", workspaceId, id],
    enabled: !!id,
  });
}

export default useGetProject;
