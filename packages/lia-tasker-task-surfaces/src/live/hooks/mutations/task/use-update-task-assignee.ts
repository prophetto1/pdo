// @ts-nocheck
import { useNativeTaskFieldMutation } from "./use-native-task-field-mutation";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import updateTaskAssignee from "@/fetchers/task/update-task-assignee";
import type Task from "@/types/task";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import { withTaskerClient } from "../../../../adapters/tasker-client";

export function useUpdateTaskAssignee() {
  const nativeMutation = useNativeTaskFieldMutation("assigneeId");
  const { workspaceId, projectId: mountedProjectId } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: mountedProjectId,
  });
  const queryClient = useQueryClient();

  const legacyMutation = useMutation({
    mutationFn: (task: Task) =>
      withTaskerClient(taskerClient, () => updateTaskAssignee(task.id, task)),
    onSuccess: (_, variables) => {
      queryClient.invalidateQueries({
        queryKey: ["task", variables.id],
      });
      queryClient.invalidateQueries({
        queryKey: ["tasks", variables.projectId],
      });
      queryClient.invalidateQueries({
        queryKey: ["notifications"],
      });
      queryClient.invalidateQueries({
        queryKey: ["projects"],
      });
      queryClient.invalidateQueries({
        queryKey: ["activities", variables.id],
      });
      queryClient.invalidateQueries({
        queryKey: ["task-relations"],
      });
    },
  });
  return nativeMutation ?? legacyMutation;
}
