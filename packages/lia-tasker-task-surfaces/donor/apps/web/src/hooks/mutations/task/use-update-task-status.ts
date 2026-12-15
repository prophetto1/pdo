// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import updateTaskStatus from "@/fetchers/task/update-task-status";
import useProjectStore from "@/store/project";
import type Task from "@/types/task";

export function useUpdateTaskStatus() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (task: Task) => updateTaskStatus(task.id, task),
    onSuccess: (_, variables) => {
      // Archive: drop the card from the local board snapshot immediately so
      // the UI does not wait on a full tasks refetch (which felt like a full
      // Tasker remount and could reset list preference — #375).
      if (variables.status === "archived") {
        const { project, setProject } = useProjectStore.getState();
        if (project?.columns) {
          setProject({
            ...project,
            columns: project.columns.map((column) => ({
              ...column,
              tasks: column.tasks.filter((task) => task.id !== variables.id),
            })),
          });
        }
      }

      queryClient.invalidateQueries({
        queryKey: ["task", variables.id],
      });
      queryClient.invalidateQueries({
        queryKey: ["tasks", variables.projectId],
      });
      queryClient.invalidateQueries({
        queryKey: ["notifications"],
      });
      // Do not invalidate ["projects"] — host Lia projects list is unrelated and
      // a broad invalidate can thrash the shell while Tasker is open.
      queryClient.invalidateQueries({
        queryKey: ["activities", variables.id],
      });
      queryClient.invalidateQueries({
        queryKey: ["task-relations"],
      });
    },
  });
}
