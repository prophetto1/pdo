// @ts-nocheck
import { useMutation } from "@tanstack/react-query";

type CreateWorkspaceRequest = {
  name: string;
  description?: string;
  logo?: string;
  slug?: string;
  keepCurrentActiveOrganization?: boolean;
  userId?: string;
};

function useCreateWorkspace() {
  return useMutation({
    mutationFn: async (_request: CreateWorkspaceRequest) => {
      throw new Error(
        "Tasker workspace creation is unavailable in mounted Lia surfaces.",
      );
    },
  });
}

export default useCreateWorkspace;
