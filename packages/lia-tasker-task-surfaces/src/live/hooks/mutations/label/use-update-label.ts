// @ts-nocheck
import { useCompatibilityTaskWrite } from "../../use-compatibility-task-write";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { UpdateLabelRequest } from "@/fetchers/label/update-label";
import updateLabel from "@/fetchers/label/update-label";
import { updateLabelInTasksCache } from "./sync-task-labels-cache";

function useUpdateLabel() {
  const queryClient = useQueryClient();
  const write = useCompatibilityTaskWrite();

  return useMutation({
    mutationFn: (variables: Parameters<typeof updateLabel>[0]) => write(() => updateLabel(variables)),
    onSuccess: (updatedLabel, variables: UpdateLabelRequest & { id: string }) => {
      // Workspace palette entry.
      queryClient.setQueryData(
        ["labels", variables.workspaceId],
        (existingLabels: Array<typeof updatedLabel> | undefined) =>
          existingLabels?.map((label) =>
            label.id === updatedLabel.id ? updatedLabel : label,
          ),
      );

      // Every task copy of this label (rename/recolor cascades server-side).
      updateLabelInTasksCache(queryClient, {
        id: updatedLabel.id,
        name: updatedLabel.name,
        color: updatedLabel.color,
      });

      void queryClient.invalidateQueries({
        queryKey: ["labels", variables.workspaceId],
      });
    },
  });
}

export default useUpdateLabel;
