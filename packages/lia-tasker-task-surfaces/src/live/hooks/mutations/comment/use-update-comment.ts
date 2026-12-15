// @ts-nocheck
import { useMutation } from "@tanstack/react-query";
import { useCompatibilityTaskWrite } from "../../use-compatibility-task-write";
import updateComment from "@/fetchers/comment/update-comment";

function useUpdateComment() {
  const write = useCompatibilityTaskWrite();

  return useMutation({
    mutationFn: (variables) =>
      write(() => updateComment(variables)),
  });
}

export default useUpdateComment;
