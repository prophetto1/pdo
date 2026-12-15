// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCompatibilityTaskWrite } from "../../use-compatibility-task-write";
import deleteComment from "@/fetchers/comment/delete-comment";

function useDeleteComment(taskId: string) {
  const queryClient = useQueryClient();
  const write = useCompatibilityTaskWrite();

  return useMutation({
    mutationFn: (variables) =>
      write(() => deleteComment(variables)),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["activities", taskId] });
    },
  });
}

export default useDeleteComment;
