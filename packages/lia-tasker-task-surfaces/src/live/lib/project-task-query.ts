import type { QueryClient } from "@tanstack/react-query";
import {
  reconcileProjectTaskStatusBatch,
  reconcileProjectTaskUpdate,
  type ProjectTaskRecord,
  type ProjectTaskSnapshot,
} from "./reconcile-project-task-update";

export type ProjectTaskScope = {
  organizationPublicId: string;
  projectPublicId: string;
};

export type ProjectTaskScopedSnapshot = {
  id: string;
  workspaceId: string;
};

/**
 * Project remains the second segment so retained donor invalidations using
 * ["tasks", projectPublicId] continue to match every organization-qualified
 * instance without allowing two organizations to share cached data.
 */
export function projectTaskQueryKey({
  organizationPublicId,
  projectPublicId,
}: ProjectTaskScope) {
  return ["tasks", projectPublicId, organizationPublicId] as const;
}

export function projectTaskSnapshotMatchesScope(
  project: unknown,
  scope: ProjectTaskScope,
): project is ProjectTaskScopedSnapshot {
  if (!project || typeof project !== "object") return false;
  const candidate = project as Partial<ProjectTaskScopedSnapshot>;
  return (
    candidate.id === scope.projectPublicId &&
    candidate.workspaceId === scope.organizationPublicId
  );
}

type ScopedProjectTaskSnapshot<TTask extends ProjectTaskRecord> =
  ProjectTaskSnapshot<TTask> & ProjectTaskScopedSnapshot;

type ProjectTaskMutationRecord = ProjectTaskRecord & {
  projectId: string;
};

export type PersistedProjectTaskCommitResult =
  | "missing-snapshot"
  | "missing-task"
  | "reconciled"
  | "scope-mismatch"
  | "superseded";

export async function commitPersistedProjectTask<
  TTask extends ProjectTaskMutationRecord,
  TProject extends ScopedProjectTaskSnapshot<TTask>,
>({
  persistedTask,
  queryClient,
  scope,
  shouldCommit,
  variables,
}: {
  persistedTask: TTask;
  queryClient: QueryClient;
  scope: ProjectTaskScope;
  shouldCommit?: () => boolean;
  variables: TTask;
}): Promise<PersistedProjectTaskCommitResult> {
  const queryKey = projectTaskQueryKey(scope);
  await queryClient.cancelQueries({ exact: true, queryKey });

  if (shouldCommit && !shouldCommit()) return "superseded";

  if (
    variables.id !== persistedTask.id ||
    variables.projectId !== scope.projectPublicId ||
    persistedTask.projectId !== scope.projectPublicId
  ) {
    await queryClient.invalidateQueries({ exact: true, queryKey });
    return "scope-mismatch";
  }

  const project = queryClient.getQueryData<TProject>(queryKey);
  if (!project) {
    await queryClient.invalidateQueries({ exact: true, queryKey });
    return "missing-snapshot";
  }
  if (!projectTaskSnapshotMatchesScope(project, scope)) {
    await queryClient.invalidateQueries({ exact: true, queryKey });
    return "scope-mismatch";
  }

  const reconciled = reconcileProjectTaskUpdate(project, persistedTask);
  if (reconciled === project) {
    await queryClient.invalidateQueries({ exact: true, queryKey });
    return "missing-task";
  }

  queryClient.setQueryData(queryKey, reconciled);
  return "reconciled";
}

export type PersistedProjectTaskStatusBatchCommitResult =
  | "count-mismatch"
  | "missing-snapshot"
  | "missing-task"
  | "reconciled"
  | "server-rejected"
  | "scope-mismatch"
  | "superseded";

export async function commitPersistedProjectTaskStatusBatch<
  TTask extends ProjectTaskMutationRecord,
  TProject extends ScopedProjectTaskSnapshot<TTask>,
>({
  queryClient,
  scope,
  shouldCommit,
  status,
  succeeded,
  taskIds,
  updatedCount,
}: {
  queryClient: QueryClient;
  scope: ProjectTaskScope;
  shouldCommit?: () => boolean;
  status: string;
  succeeded: boolean;
  taskIds: readonly string[];
  updatedCount: number;
}): Promise<PersistedProjectTaskStatusBatchCommitResult> {
  const queryKey = projectTaskQueryKey(scope);
  await queryClient.cancelQueries({ exact: true, queryKey });

  if (shouldCommit && !shouldCommit()) return "superseded";

  if (!succeeded) {
    await queryClient.invalidateQueries({ exact: true, queryKey });
    return "server-rejected";
  }

  if (updatedCount !== new Set(taskIds).size) {
    await queryClient.invalidateQueries({ exact: true, queryKey });
    return "count-mismatch";
  }

  const project = queryClient.getQueryData<TProject>(queryKey);
  if (!project) {
    await queryClient.invalidateQueries({ exact: true, queryKey });
    return "missing-snapshot";
  }
  if (!projectTaskSnapshotMatchesScope(project, scope)) {
    await queryClient.invalidateQueries({ exact: true, queryKey });
    return "scope-mismatch";
  }

  const reconciled = reconcileProjectTaskStatusBatch(project, taskIds, status);
  if (reconciled.missingTaskIds.length > 0) {
    await queryClient.invalidateQueries({ exact: true, queryKey });
    return "missing-task";
  }

  queryClient.setQueryData(queryKey, reconciled.project);
  return "reconciled";
}
