// @ts-nocheck
import type { QueryClient } from "@tanstack/react-query";
import type { ProjectWithTasks } from "@/types/project";
import type Task from "@/types/task";

type TaskLabel = NonNullable<Task["labels"]>[number];
type TaskLabelsUpdater = (labels: TaskLabel[]) => TaskLabel[];

function updateTaskLabels(
  task: Task,
  taskId: string,
  updater: TaskLabelsUpdater,
): Task {
  if (task.id !== taskId) {
    return task;
  }

  return {
    ...task,
    labels: updater(task.labels ?? []),
  };
}

export function updateTaskLabelsInProject(
  project: ProjectWithTasks,
  taskId: string,
  updater: TaskLabelsUpdater,
): ProjectWithTasks {
  return {
    ...project,
    columns: project.columns.map((column) => ({
      ...column,
      tasks: column.tasks.map((task) =>
        updateTaskLabels(task, taskId, updater),
      ),
    })),
    plannedTasks: project.plannedTasks.map((task) =>
      updateTaskLabels(task, taskId, updater),
    ),
    archivedTasks: project.archivedTasks.map((task) =>
      updateTaskLabels(task, taskId, updater),
    ),
  };
}

export function syncTaskLabelsInTasksCache(
  queryClient: QueryClient,
  taskId: string,
  updater: TaskLabelsUpdater,
) {
  queryClient.setQueriesData<ProjectWithTasks | undefined>(
    {
      queryKey: ["tasks"],
    },
    (existingProject) =>
      existingProject
        ? updateTaskLabelsInProject(existingProject, taskId, updater)
        : existingProject,
  );
}

export function addLabelToTaskInTasksCache(
  queryClient: QueryClient,
  taskId: string,
  label: TaskLabel,
) {
  syncTaskLabelsInTasksCache(queryClient, taskId, (existingLabels) => {
    const alreadyExists = existingLabels.some(
      (existingLabel) => existingLabel.id === label.id,
    );

    return alreadyExists ? existingLabels : [...existingLabels, label];
  });
}

export function removeLabelFromTaskInTasksCache(
  queryClient: QueryClient,
  taskId: string,
  labelId: string,
) {
  syncTaskLabelsInTasksCache(queryClient, taskId, (existingLabels) =>
    existingLabels.filter((label) => label.id !== labelId),
  );
}

/**
 * A workspace-label rename/recolor cascades to every task copy server-side,
 * so patch every task snapshot in cache by label id.
 */
export function updateLabelInTasksCache(
  queryClient: QueryClient,
  label: TaskLabel,
) {
  syncTaskLabelsInTasksCacheForAllTasks(queryClient, (existingLabels) =>
    existingLabels.map((existingLabel) =>
      existingLabel.id === label.id ? { ...existingLabel, ...label } : existingLabel,
    ),
  );
}

function syncTaskLabelsInTasksCacheForAllTasks(
  queryClient: QueryClient,
  updater: (labels: TaskLabel[]) => TaskLabel[],
) {
  queryClient.setQueriesData<ProjectWithTasks | undefined>(
    {
      queryKey: ["tasks"],
    },
    (existingProject) =>
      existingProject
        ? {
            ...existingProject,
            columns: existingProject.columns.map((column) => ({
              ...column,
              tasks: column.tasks.map((task) => ({
                ...task,
                labels: updater(task.labels ?? []),
              })),
            })),
            plannedTasks: existingProject.plannedTasks.map((task) => ({
              ...task,
              labels: updater(task.labels ?? []),
            })),
            archivedTasks: existingProject.archivedTasks.map((task) => ({
              ...task,
              labels: updater(task.labels ?? []),
            })),
          }
        : existingProject,
  );
}
