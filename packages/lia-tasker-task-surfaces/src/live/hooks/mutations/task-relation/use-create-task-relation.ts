// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCompatibilityTaskWrite } from "../../use-compatibility-task-write";
import createTaskRelation from "@/fetchers/task-relation/create-task-relation";

function useCreateTaskRelation() {
  const queryClient = useQueryClient();
  const write = useCompatibilityTaskWrite();

  return useMutation({
    mutationFn: (variables) =>
      write(() => createTaskRelation(variables)),
    onSuccess: (_, variables) => {
      queryClient.invalidateQueries({
        queryKey: ["task-relations", variables.sourceTaskId],
      });
      queryClient.invalidateQueries({
        queryKey: ["task-relations", variables.targetTaskId],
      });
    },
  });
}

export default useCreateTaskRelation;
