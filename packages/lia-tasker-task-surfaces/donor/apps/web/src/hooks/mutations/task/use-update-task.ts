// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import updateTask from "@/fetchers/task/update-task";
import type Task from "@/types/task";

type UseUpdateTaskOptions = {
  refreshProjectTasks?: boolean;
};

export function useUpdateTask({
  refreshProjectTasks = false,
}: UseUpdateTaskOptions = {}) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (task: Task) => updateTask(task.id, task),
    onSuccess: (_, variables) => {
      // Keep the default path narrow: kanban/list DnD already applies an
      // optimistic project snapshot, and refetching mid-queue snaps cards back.
      queryClient.invalidateQueries({
        queryKey: ["task", variables.id],
      });
      if (refreshProjectTasks && variables.projectId) {
        queryClient.invalidateQueries({
          queryKey: ["tasks", variables.projectId],
        });
      }
      queryClient.invalidateQueries({
        queryKey: ["notifications"],
      });
      queryClient.invalidateQueries({
        queryKey: ["activities", variables.id],
      });
    },
  });
}
