export type ProjectTaskRecord = {
  externalLinks?: unknown;
  id: string;
  labels?: unknown;
  position?: number | null;
  status: string;
};

type ProjectTaskColumn<TTask extends ProjectTaskRecord> = {
  id: string;
  slug?: string;
  tasks: TTask[];
};

export type ProjectTaskSnapshot<TTask extends ProjectTaskRecord> = {
  archivedTasks: TTask[];
  columns: Array<ProjectTaskColumn<TTask>>;
  plannedTasks: TTask[];
};

function taskById<TTask extends ProjectTaskRecord>(
  project: ProjectTaskSnapshot<TTask>,
  taskId: string,
): TTask | undefined {
  return (
    project.columns
      .flatMap((column) => column.tasks)
      .find((task) => task.id === taskId) ??
    project.plannedTasks.find((task) => task.id === taskId) ??
    project.archivedTasks.find((task) => task.id === taskId)
  );
}

function orderByPosition<TTask extends ProjectTaskRecord>(
  tasks: TTask[],
): TTask[] {
  return tasks.sort(
    (left, right) =>
      (left.position ?? Number.MAX_SAFE_INTEGER) -
      (right.position ?? Number.MAX_SAFE_INTEGER),
  );
}

/**
 * Reconciles a persisted task update into the aggregate project snapshot shared
 * by Board, Backlog, Calendar, and Gantt.
 */
export function reconcileProjectTaskUpdate<
  TTask extends ProjectTaskRecord,
  TProject extends ProjectTaskSnapshot<TTask>,
>(project: TProject, update: TTask): TProject {
  const existing = taskById(project, update.id);
  if (!existing) return project;

  const nextTask = {
    ...existing,
    ...update,
    ...(Object.prototype.hasOwnProperty.call(existing, "labels")
      ? { labels: existing.labels }
      : {}),
    ...(Object.prototype.hasOwnProperty.call(existing, "externalLinks")
      ? { externalLinks: existing.externalLinks }
      : {}),
  } as TTask;

  const targetColumn = project.columns.find(
    (column) => column.id === update.status || column.slug === update.status,
  );
  if (
    update.status !== "archived" &&
    update.status !== "planned" &&
    !targetColumn
  ) {
    return {
      ...project,
      columns: project.columns.map((column) => ({
        ...column,
        tasks: column.tasks.map((task) =>
          task.id === update.id ? nextTask : task,
        ),
      })),
      plannedTasks: project.plannedTasks.map((task) =>
        task.id === update.id ? nextTask : task,
      ),
      archivedTasks: project.archivedTasks.map((task) =>
        task.id === update.id ? nextTask : task,
      ),
    } as TProject;
  }

  const columns = project.columns.map((column) => ({
    ...column,
    tasks: column.tasks.filter((task) => task.id !== update.id),
  }));
  const plannedTasks = project.plannedTasks.filter(
    (task) => task.id !== update.id,
  );
  const archivedTasks = project.archivedTasks.filter(
    (task) => task.id !== update.id,
  );

  if (update.status === "planned") {
    plannedTasks.push(nextTask);
  } else if (update.status === "archived") {
    archivedTasks.push(nextTask);
  } else {
    columns
      .find(
        (column) =>
          column.id === update.status || column.slug === update.status,
      )
      ?.tasks.push(nextTask);
  }

  return {
    ...project,
    columns: columns.map((column) => ({
      ...column,
      tasks: orderByPosition(column.tasks),
    })),
    plannedTasks: orderByPosition(plannedTasks),
    archivedTasks: orderByPosition(archivedTasks),
  } as TProject;
}

export function reconcileProjectTaskStatusBatch<
  TTask extends ProjectTaskRecord,
  TProject extends ProjectTaskSnapshot<TTask>,
>(
  project: TProject,
  taskIds: readonly string[],
  status: string,
): { missingTaskIds: string[]; project: TProject } {
  const missingTaskIds: string[] = [];
  let reconciledProject = project;

  for (const taskId of new Set(taskIds)) {
    const existing = taskById(reconciledProject, taskId);
    if (!existing) {
      missingTaskIds.push(taskId);
      continue;
    }

    reconciledProject = reconcileProjectTaskUpdate(reconciledProject, {
      ...existing,
      status,
    });
  }

  return { missingTaskIds, project: reconciledProject };
}
