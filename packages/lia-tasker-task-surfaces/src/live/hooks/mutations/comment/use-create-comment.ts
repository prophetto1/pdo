// @ts-nocheck
import { useMutation } from "@tanstack/react-query";
import { useCompatibilityTaskWrite } from "../../use-compatibility-task-write";
import createComment from "@/fetchers/comment/create-comment";

function useCreateComment() {
  const write = useCompatibilityTaskWrite();

  return useMutation({
    mutationFn: (variables) =>
      write(() => createComment(variables)),
  });
}

export default useCreateComment;
