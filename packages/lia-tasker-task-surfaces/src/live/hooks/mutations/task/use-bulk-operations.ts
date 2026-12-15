// @ts-nocheck
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import {
  bulkOperation,
  type BulkOperationPayload,
} from "@/fetchers/task/bulk-operation";
import { useProjectStoreApi } from "@/store/project";
import { useTaskerClient } from "../../../../adapters/tasker-client-context";
import {
  abortProjectTaskMutation,
  beginProjectTaskMutation,
  completeProjectTaskMutation,
  convergeProjectTaskQuery,
  isProjectTaskMutationCurrent,
  type ProjectTaskMutationToken,
  waitForProjectTaskMutationTurn,
} from "../../../lib/project-task-mutation-order";
import {
  commitPersistedProjectTaskStatusBatch,
  projectTaskQueryKey,
  projectTaskSnapshotMatchesScope,
  type ProjectTaskScope,
} from "../../../lib/project-task-query";

const uniqueTaskIds = (taskIds: string[]) => [...new Set(taskIds)];

export function useBulkOperations() {
  const taskerClient = useTaskerClient();
  const queryClient = useQueryClient();
  const projectStore = useProjectStoreApi();
  const storeGuardByIds = useRef(new WeakMap<object, () => boolean>());
  const activeMutationToken = useRef<ProjectTaskMutationToken | null>(null);
  const mutationTokenByResult = useRef(
    new WeakMap<object, ProjectTaskMutationToken>(),
  );
  const { workspaceId, projectId: mountedProjectId } = useParams();
  const scope: ProjectTaskScope = {
    organizationPublicId: workspaceId,
    projectPublicId: mountedProjectId,
  };
  const queryKey = projectTaskQueryKey(scope);

  useEffect(
    () => () => {
      abortProjectTaskMutation(activeMutationToken.current);
    },
    [],
  );

  const assertScope = () => {
    if (!workspaceId || !mountedProjectId) {
      throw new Error("Bulk task mutation requires a mounted Tasker scope.");
    }
  };

  const cancelExactTasks = async (
    variables: string[] | { taskIds: string[] },
  ) => {
    const isStoreCurrent = projectStore.capture();
    if (!isStoreCurrent()) throw new Error("Task surface is no longer active.");
    storeGuardByIds.current.set(
      Array.isArray(variables) ? variables : variables.taskIds,
      isStoreCurrent,
    );
    assertScope();
    await queryClient.cancelQueries({ exact: true, queryKey });
    if (!isStoreCurrent()) throw new Error("Task surface is no longer active.");
    return { isStoreCurrent };
  };

  const runBulkOperation = async (
    taskIds: string[],
    operation: BulkOperationPayload["operation"],
    value?: string | null,
  ) => {
    assertScope();
    const payload: BulkOperationPayload = {
      operation,
      taskIds: uniqueTaskIds(taskIds),
      ...(value === undefined ? {} : { value }),
    };
    const token = beginProjectTaskMutation(scope, payload.taskIds);
    activeMutationToken.current = token;
    try {
      await waitForProjectTaskMutationTurn(token);
      if (!storeGuardByIds.current.get(taskIds)?.())
        throw new Error("Task surface is no longer active.");
      const result = await bulkOperation(
        payload,
        scope,
        token.signal,
        taskerClient,
      );
      mutationTokenByResult.current.set(result, token);
      return result;
    } finally {
      completeProjectTaskMutation(token);
    }
  };

  type BulkMutationVariables = string[] | { taskIds: string[] };

  const taskIdsFromVariables = (variables: BulkMutationVariables) =>
    uniqueTaskIds(Array.isArray(variables) ? variables : variables.taskIds);

  const convergeTasks = async (taskIds: string[]) => {
    const ids = uniqueTaskIds(taskIds);
    await convergeProjectTaskQuery(queryClient, scope, ids);
  };

  const refreshPersistedResult = async (
    result: object,
    variables: BulkMutationVariables,
  ) => {
    const isStoreCurrent = storeGuardByIds.current.get(
      Array.isArray(variables) ? variables : variables.taskIds,
    );
    if (!isStoreCurrent?.()) return false;
    const token = mutationTokenByResult.current.get(result);
    await convergeTasks(taskIdsFromVariables(variables));
    return Boolean(
      isStoreCurrent() && token && isProjectTaskMutationCurrent(token),
    );
  };

  const handleMutationError = async (
    _error: unknown,
    variables: BulkMutationVariables,
  ) => {
    if (
      !storeGuardByIds.current.get(
        Array.isArray(variables) ? variables : variables.taskIds,
      )?.()
    )
      return;
    await convergeTasks(taskIdsFromVariables(variables));
  };

  const commitStatus = async (
    result: { success: boolean; updatedCount: number },
    taskIds: string[],
    status: string,
  ) => {
    const isStoreCurrent = storeGuardByIds.current.get(taskIds);
    if (!isStoreCurrent?.()) return;
    const ids = uniqueTaskIds(taskIds);
    const token = mutationTokenByResult.current.get(result);
    if (!token) {
      await convergeTasks(ids);
      return;
    }

    const commitResult = await commitPersistedProjectTaskStatusBatch({
      queryClient,
      scope,
      shouldCommit: () =>
        isStoreCurrent() && isProjectTaskMutationCurrent(token),
      status,
      succeeded: result.success === true,
      taskIds: ids,
      updatedCount: result.updatedCount,
    });

    if (!isStoreCurrent()) return;
    if (commitResult === "superseded") {
      await convergeTasks(ids);
      return;
    }
    if (
      result.success !== true ||
      result.updatedCount !== ids.length ||
      commitResult === "count-mismatch" ||
      commitResult === "missing-snapshot" ||
      commitResult === "missing-task" ||
      commitResult === "server-rejected" ||
      commitResult === "scope-mismatch" ||
      !isProjectTaskMutationCurrent(token)
    ) {
      await convergeTasks(ids);
      return;
    }

    const { project, setProject } = projectStore.store.getState();
    if (
      !project ||
      project.id !== scope.projectPublicId ||
      project.workspaceId !== scope.organizationPublicId
    ) {
      await convergeTasks(ids);
      return;
    }

    const cachedProject = queryClient.getQueryData(queryKey);
    if (
      commitResult === "reconciled" &&
      cachedProject &&
      projectTaskSnapshotMatchesScope(cachedProject, scope)
    ) {
      setProject(cachedProject);
      return;
    }

    await convergeTasks(ids);
  };

  const bulkDelete = useMutation({
    mutationFn: (taskIds: string[]) => runBulkOperation(taskIds, "delete"),
    onError: handleMutationError,
    onMutate: cancelExactTasks,
    onSuccess: refreshPersistedResult,
  });

  const bulkArchive = useMutation({
    mutationFn: (taskIds: string[]) =>
      runBulkOperation(taskIds, "updateStatus", "archived"),
    onError: handleMutationError,
    onMutate: cancelExactTasks,
    onSuccess: (result, taskIds) => commitStatus(result, taskIds, "archived"),
  });

  const bulkChangeStatus = useMutation({
    mutationFn: ({ taskIds, status }: { taskIds: string[]; status: string }) =>
      runBulkOperation(taskIds, "updateStatus", status),
    onError: handleMutationError,
    onMutate: cancelExactTasks,
    onSuccess: (result, { taskIds, status }) =>
      commitStatus(result, taskIds, status),
  });

  const bulkAssign = useMutation({
    mutationFn: ({ taskIds, userId }: { taskIds: string[]; userId: string }) =>
      runBulkOperation(taskIds, "updateAssignee", userId),
    onError: handleMutationError,
    onMutate: cancelExactTasks,
    onSuccess: refreshPersistedResult,
  });

  const bulkMoveToBacklog = useMutation({
    mutationFn: (taskIds: string[]) =>
      runBulkOperation(taskIds, "updateStatus", "planned"),
    onError: handleMutationError,
    onMutate: cancelExactTasks,
    onSuccess: (result, taskIds) => commitStatus(result, taskIds, "planned"),
  });

  const bulkMoveToBoard = useMutation({
    mutationFn: ({ taskIds, status }: { taskIds: string[]; status: string }) =>
      runBulkOperation(taskIds, "updateStatus", status),
    onError: handleMutationError,
    onMutate: cancelExactTasks,
    onSuccess: (result, { taskIds, status }) =>
      commitStatus(result, taskIds, status),
  });

  const bulkPriority = useMutation({
    mutationFn: ({
      taskIds,
      priority,
    }: {
      taskIds: string[];
      priority: string;
    }) => runBulkOperation(taskIds, "updatePriority", priority),
    onError: handleMutationError,
    onMutate: cancelExactTasks,
    onSuccess: refreshPersistedResult,
  });

  const bulkAddLabel = useMutation({
    mutationFn: ({
      taskIds,
      labelId,
    }: {
      taskIds: string[];
      labelId: string;
    }) => runBulkOperation(taskIds, "addLabel", labelId),
    onError: handleMutationError,
    onMutate: cancelExactTasks,
    onSuccess: async (result, variables) => {
      if (await refreshPersistedResult(result, variables)) {
        await queryClient.invalidateQueries({ queryKey: ["labels"] });
      }
    },
  });

  const bulkDueDate = useMutation({
    mutationFn: ({
      taskIds,
      dueDate,
    }: {
      taskIds: string[];
      dueDate: string | null;
    }) => runBulkOperation(taskIds, "updateDueDate", dueDate),
    onError: handleMutationError,
    onMutate: cancelExactTasks,
    onSuccess: refreshPersistedResult,
  });

  return {
    bulkDelete: bulkDelete.mutateAsync,
    bulkArchive: bulkArchive.mutateAsync,
    bulkChangeStatus: bulkChangeStatus.mutateAsync,
    bulkAssign: bulkAssign.mutateAsync,
    bulkMoveToBacklog: bulkMoveToBacklog.mutateAsync,
    bulkMoveToBoard: bulkMoveToBoard.mutateAsync,
    bulkPriority: bulkPriority.mutateAsync,
    bulkAddLabel: bulkAddLabel.mutateAsync,
    bulkDueDate: bulkDueDate.mutateAsync,
  };
}
