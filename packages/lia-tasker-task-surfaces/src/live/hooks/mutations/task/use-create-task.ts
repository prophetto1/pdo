// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import createTask, {
  type CreateTaskRequest,
} from "@/fetchers/task/create-task";
import { parseTaskCalendarDate } from "@/lib/gantt-dates";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import { withTaskerClient } from "../../../../adapters/tasker-client";

function useCreateTask() {
  const { workspaceId, projectId: mountedProjectId } = useParams();
  const taskerClient = useTaskerClient({
    organizationPublicId: workspaceId,
    projectPublicId: mountedProjectId,
  });
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({
      title,
      description,
      userId,
      projectId,
      status,
      startDate,
      dueDate,
      priority,
    }: CreateTaskRequest) =>
      withTaskerClient(taskerClient, () =>
        createTask(
          title,
          description,
          projectId,
          userId ?? "",
          status,
          parseTaskCalendarDate(startDate) ?? undefined,
          parseTaskCalendarDate(dueDate) ?? undefined,
          priority,
        ),
      ),
    onSuccess: (_data, variables) => {
      void queryClient.invalidateQueries({
        queryKey: ["tasks", variables.projectId],
      });
    },
  });
}

export default useCreateTask;
