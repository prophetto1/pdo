// @ts-nocheck
import { useMutation } from "@tanstack/react-query";
import { useCompatibilityTaskWrite } from "../../use-compatibility-task-write";
import deleteTask from "@/fetchers/task/delete-task";

export function useDeleteTask() {
  const write = useCompatibilityTaskWrite();

  return useMutation({
    mutationFn: (taskId: string) =>
      write(() => deleteTask(taskId)),
  });
}
