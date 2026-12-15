// @ts-nocheck
import { useNativeTaskFieldMutation } from "./use-native-task-field-mutation";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import updateTaskStatus from "@/fetchers/task/update-task-status";
import { useProjectStoreApi } from "@/store/project";
import type Task from "@/types/task";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import {
  commitPersistedProjectTask,
  projectTaskQueryKey,
  type ProjectTaskScope,
} from "../../../lib/project-task-query";
import {
  abortProjectTaskMutation,
  beginProjectTaskMutation,
  completeProjectTaskMutation,
  convergeProjectTaskQuery,
  isProjectTaskMutationCurrent,
  type ProjectTaskMutationToken,
  waitForProjectTaskMutationTurn,
} from "../../../lib/project-task-mutation-order";
import { reconcileProjectTaskUpdate } from "../../../lib/reconcile-project-task-update";

export function useUpdateTaskStatus() {
  const nativeMutation = useNativeTaskFieldMutation("status");
  const taskerClient = useTaskerClient();
  const queryClient = useQueryClient();
  const projectStore = useProjectStoreApi();
  const storeGuardByVariables = useRef(new WeakMap<object, () => boolean>());
  const activeMutationToken = useRef<ProjectTaskMutationToken | null>(null);
  const mutationTokenByResult = useRef(
    new WeakMap<object, ProjectTaskMutationToken>(),
  );
  const { workspaceId, projectId: mountedProjectId } = useParams();
  const scope: ProjectTaskScope = {
    organizationPublicId: workspaceId,
    projectPublicId: mountedProjectId,
  };

  useEffect(
    () => () => {
      abortProjectTaskMutation(activeMutationToken.current);
    },
    [],
  );

  const assertTaskScope = (task: Task) => {
    if (!workspaceId || task.projectId !== mountedProjectId) {
      throw new Error(
        "Task mutation project does not match the mounted Tasker scope.",
      );
    }
  };

  const legacyMutation = useMutation({
    mutationFn: async (task: Task) => {
      assertTaskScope(task);
      const token = beginProjectTaskMutation(scope, [task.id]);
      activeMutationToken.current = token;
      try {
        await waitForProjectTaskMutationTurn(token);
        if (!storeGuardByVariables.current.get(task)?.())
          throw new Error("Task surface is no longer active.");
        const persistedTask = await updateTaskStatus(
          task.id,
          task,
          scope,
          token.signal,
          taskerClient,
        );
        mutationTokenByResult.current.set(persistedTask, token);
        return persistedTask;
      } finally {
        completeProjectTaskMutation(token);
      }
    },
    onMutate: async (variables) => {
      const isStoreCurrent = projectStore.capture();
      if (!isStoreCurrent())
        throw new Error("Task surface is no longer active.");
      storeGuardByVariables.current.set(variables, isStoreCurrent);
      assertTaskScope(variables);
      await queryClient.cancelQueries({
        exact: true,
        queryKey: projectTaskQueryKey(scope),
      });
      if (!isStoreCurrent())
        throw new Error("Task surface is no longer active.");
      return { isStoreCurrent };
    },
    onSuccess: async (persistedTask, variables, context) => {
      const isStoreCurrent = context?.isStoreCurrent;
      if (!isStoreCurrent?.()) return;
      const token = mutationTokenByResult.current.get(persistedTask);
      if (!token) {
        await convergeProjectTaskQuery(queryClient, scope, [variables.id]);
        return;
      }
      const commitResult = await commitPersistedProjectTask({
        persistedTask,
        queryClient,
        scope,
        shouldCommit: () =>
          isStoreCurrent() && isProjectTaskMutationCurrent(token),
        variables,
      });

      if (!isStoreCurrent()) return;
      if (commitResult === "superseded") {
        await convergeProjectTaskQuery(queryClient, scope, [variables.id]);
        return;
      }
      if (
        commitResult !== "reconciled" ||
        !isProjectTaskMutationCurrent(token)
      ) {
        await convergeProjectTaskQuery(queryClient, scope, [variables.id]);
        return;
      }

      const { project, setProject } = projectStore.store.getState();
      if (
        project?.id === variables.projectId &&
        project.workspaceId === scope.organizationPublicId
      ) {
        const reconciledProject = reconcileProjectTaskUpdate(
          project,
          persistedTask,
        );
        if (reconciledProject !== project) setProject(reconciledProject);
      }

      await queryClient.invalidateQueries({
        queryKey: ["task", variables.id],
      });
      if (!isStoreCurrent()) return;
      if (!isStoreCurrent()) return;
      await queryClient.invalidateQueries({ queryKey: ["notifications"] });
      if (!isStoreCurrent()) return;
      await queryClient.invalidateQueries({
        queryKey: ["activities", variables.id],
      });
      if (!isStoreCurrent()) return;
      await queryClient.invalidateQueries({ queryKey: ["task-relations"] });
    },
    onError: async (_error, variables) => {
      if (!storeGuardByVariables.current.get(variables)?.()) return;
      await convergeProjectTaskQuery(queryClient, scope, [variables.id]);
    },
  });
  return nativeMutation ?? legacyMutation;
}
