// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCompatibilityTaskWrite } from "../../use-compatibility-task-write";
import deleteTaskRelation from "@/fetchers/task-relation/delete-task-relation";

function useDeleteTaskRelation(taskId: string) {
  const queryClient = useQueryClient();
  const write = useCompatibilityTaskWrite();

  return useMutation({
    mutationFn: (variables) =>
      write(() => deleteTaskRelation(variables)),
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: ["task-relations", taskId],
      });
    },
  });
}

export default useDeleteTaskRelation;
