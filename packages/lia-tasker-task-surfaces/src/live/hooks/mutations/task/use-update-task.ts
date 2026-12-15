// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import updateTask from "@/fetchers/task/update-task";
import { useProjectStoreApi } from "@/store/project";
import type Task from "@/types/task";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import {
  commitPersistedProjectTask,
  type ProjectTaskScope,
} from "../../../lib/project-task-query";
import {
  abortProjectTaskMutations,
  admitProjectTaskMutation,
  completeProjectTaskMutation,
  convergeProjectTaskQuery,
  isProjectTaskMutationCurrent,
  type ProjectTaskMutationToken,
} from "../../../lib/project-task-mutation-order";
import { reconcileProjectTaskUpdate } from "../../../lib/reconcile-project-task-update";

type UseUpdateTaskOptions = {
  refreshProjectTasks?: boolean;
};

export function useUpdateTask({
  refreshProjectTasks = false,
}: UseUpdateTaskOptions = {}) {
  const taskerClient = useTaskerClient();
  const queryClient = useQueryClient();
  const projectStore = useProjectStoreApi();
  const storeGuardByVariables = useRef(new WeakMap<object, () => boolean>());
  // Token SET, not a single ref: rapid sequential mutations queue several
  // not-yet-started tokens at once, and the unmount sweep must abort ALL of
  // them (a single ref only aborted the newest — the older queued ones
  // leaked).
  const activeMutationTokens = useRef(new Set<ProjectTaskMutationToken>());
  // React Query gives mutationFn the same `variables` object that onMutate
  // received, so the admitted token is handed from onMutate to mutationFn
  // through a WeakMap keyed on it (onMutate context is not visible to
  // mutationFn).
  const mutationTokenByVariables = useRef(
    new WeakMap<object, ProjectTaskMutationToken>(),
  );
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
      // Abort every tracked not-started token; started (in-flight) tokens
      // are left to settle — the coordinator no-ops on them.
      abortProjectTaskMutations(activeMutationTokens.current);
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

  return useMutation({
    mutationFn: async (task: Task) => {
      assertTaskScope(task);
      // The turn was acquired (and the query cancelled under it) by the
      // fenced admission in onMutate — React Query runs onMutate before
      // mutationFn, so acquiring it here would leave a window after the
      // cancel in which a refetch could be admitted (the defect-1 race).
      const token = mutationTokenByVariables.current.get(task);
      if (!token) {
        throw new Error(
          "Task mutation was dispatched without a fenced admission token.",
        );
      }
      try {
        if (!storeGuardByVariables.current.get(task)?.())
          throw new Error("Task surface is no longer active.");
        const persistedTask = await updateTask(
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
        activeMutationTokens.current.delete(token);
      }
    },
    onMutate: async (variables) => {
      const isStoreCurrent = projectStore.capture();
      if (!isStoreCurrent())
        throw new Error("Task surface is no longer active.");
      storeGuardByVariables.current.set(variables, isStoreCurrent);
      assertTaskScope(variables);
      // Fenced admission: registers the mutation turn synchronously, waits
      // for it, and cancels the project-task query while HOLDING the turn —
      // no convergence refetch can be admitted between the cancel and the
      // dispatch in mutationFn.
      const token = await admitProjectTaskMutation(
        queryClient,
        scope,
        [variables.id],
        {
          onBegin: (admitted) => {
            activeMutationTokens.current.add(admitted);
          },
        },
      ).catch((error) => {
        activeMutationTokens.current.forEach((tracked) => {
          if (tracked.signal.aborted) {
            activeMutationTokens.current.delete(tracked);
          }
        });
        throw error;
      });
      mutationTokenByVariables.current.set(variables, token);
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
      if (refreshProjectTasks) {
        await convergeProjectTaskQuery(queryClient, scope, [variables.id]);
      }
      if (!isStoreCurrent()) return;
      await queryClient.invalidateQueries({ queryKey: ["notifications"] });
      if (!isStoreCurrent()) return;
      await queryClient.invalidateQueries({
        queryKey: ["activities", variables.id],
      });
    },
    onError: async (_error, variables) => {
      if (!storeGuardByVariables.current.get(variables)?.()) return;
      await convergeProjectTaskQuery(queryClient, scope, [variables.id]);
    },
  });
}
