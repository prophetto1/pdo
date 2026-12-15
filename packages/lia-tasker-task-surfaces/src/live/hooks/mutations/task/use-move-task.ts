// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import moveTask from "@/fetchers/task/move-task";
import { toast } from "@/lib/toast";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import { withTaskerClient } from "../../../../adapters/tasker-client";

export function useMoveTask() {
  const { workspaceId, projectId: mountedProjectId } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: mountedProjectId,
  });
  const { t } = useTranslation();
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (variables: Parameters<typeof moveTask>[0]) =>
      withTaskerClient(taskerClient, () => moveTask(variables)),
    onSuccess: (result, variables) => {
      toast.success(t("tasks:move.success"));
      const movedTaskIds = new Set([
        variables.taskId,
        ...result.movedTaskIds,
      ]);
      for (const taskId of movedTaskIds) {
        queryClient.invalidateQueries({
          queryKey: ["task", taskId],
        });
        queryClient.invalidateQueries({
          queryKey: ["activities", taskId],
        });
      }
      queryClient.invalidateQueries({
        queryKey: ["tasks", result.sourceProjectId],
      });
      queryClient.invalidateQueries({
        queryKey: ["tasks", result.destinationProjectId],
      });
      queryClient.invalidateQueries({
        queryKey: ["projects"],
      });
      const movedProjectIds = new Set([
        result.sourceProjectId,
        result.destinationProjectId,
      ]);
      queryClient.invalidateQueries({
        predicate: ({ queryKey }) =>
          queryKey[0] === "tasker-notifications" &&
          movedProjectIds.has(queryKey[3]),
      });
    },
    onError: (error) => {
      toast.error(
        error instanceof Error ? error.message : t("tasks:move.error"),
      );
    },
  });
}
