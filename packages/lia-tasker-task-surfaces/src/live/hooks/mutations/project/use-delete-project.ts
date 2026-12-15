// @ts-nocheck
import { useMutation } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import deleteProject from "@/fetchers/project/delete-project";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

function useDeleteProject() {
  const {
    workspaceId: mountedWorkspaceId,
    projectId: mountedProjectId,
  } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: mountedWorkspaceId,
    projectPublicId: mountedProjectId,
  });

  return useMutation({
    mutationFn: (variables) =>
      withTaskerClient(taskerClient, () => deleteProject(variables)),
  });
}

export default useDeleteProject;
