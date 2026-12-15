// @ts-nocheck
import { useMutation } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import createProject from "@/fetchers/project/create-project";
import { withTaskerClient } from "../../../../adapters/tasker-client";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";

function useCreateProject({
  name,
  slug,
  workspaceId,
  icon,
}: {
  name: string;
  slug: string;
  workspaceId: string;
  icon: string;
}) {
  const {
    workspaceId: mountedWorkspaceId,
    projectId: mountedProjectId,
  } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: mountedWorkspaceId,
    projectPublicId: mountedProjectId,
  });

  return useMutation({
    mutationFn: () => {
      if (workspaceId !== mountedWorkspaceId) {
        throw new Error(
          "Project creation workspace does not match the mounted Tasker scope.",
        );
      }
      return withTaskerClient(taskerClient, () =>
        createProject({ name, slug, workspaceId, icon }),
      );
    },
  });
}

export default useCreateProject;
