import type {
  NativeTaskBoard,
  NativeTaskPatchIntent,
  NativeTaskSummary,
} from "../../adapters/native-task-surface";

export type TaskListChange = { taskId: string; intent: NativeTaskPatchIntent };
type Section = {
  id: string;
  slug: string;
  tasks: readonly NativeTaskSummary[];
};

/** Calculate positions on the full server board, including rows hidden by a filter. */
export function nativeTaskReorder(
  board: NativeTaskBoard,
  view: "columns" | "backlog",
  activeId: string,
  overId: string,
): TaskListChange[] {
  if (activeId === overId) return [];
  const sections: readonly Section[] =
    view === "columns"
      ? board.columns
      : [
          { id: "planned", slug: "planned", tasks: board.plannedTasks },
          { id: "archived", slug: "archived", tasks: board.archivedTasks },
        ];
  const source = sections.find((section) =>
    section.tasks.some((task) => task.id === activeId),
  );
  const destination = sections.find(
    (section) =>
      section.id === overId || section.tasks.some((task) => task.id === overId),
  );
  if (!source || !destination)
    throw new Error("The task list changed. Check the current order.");
  const sourceIndex = source.tasks.findIndex((task) => task.id === activeId);
  const moved = source.tasks[sourceIndex];
  const cross = source !== destination;
  if (cross && view === "columns") {
    const final = new Set([
      "archived",
      ...board.columns
        .filter((column) => column.isFinal)
        .map((column) => column.slug),
    ]);
    const children = [
      ...board.columns.flatMap((column) => column.tasks),
      ...board.plannedTasks,
      ...board.archivedTasks,
      ...board.unmappedTasks,
    ];
    if (
      children.some(
        (task) => task.parentTaskId === activeId && !final.has(task.status),
      )
    )
      throw new Error("Complete all subtasks before moving this task.");
  }
  const remaining = source.tasks.filter((task) => task.id !== activeId);
  const ordered = cross ? [...destination.tasks] : [...remaining];
  const targetIndex =
    overId === destination.id
      ? ordered.length
      : destination.tasks.findIndex((task) => task.id === overId) +
        (cross ? 1 : 0);
  if (!cross && targetIndex === sourceIndex) return [];
  ordered.splice(targetIndex, 0, moved);
  const changes: TaskListChange[] = [];
  if (cross)
    changes.push({
      taskId: moved.id,
      intent: { status: destination.slug, position: targetIndex },
    });
  function positions(tasks: readonly NativeTaskSummary[]) {
    tasks.forEach((task, position) => {
      if (task.position !== position && !(cross && task.id === activeId))
        changes.push({ taskId: task.id, intent: { position } });
    });
  }
  positions(ordered);
  if (cross) positions(remaining);
  return changes;
}

/** Archive only the rows shown to the user when the confirmation was opened. */
export function nativeTaskArchive(
  board: NativeTaskBoard,
  columnId: string,
  ids: readonly string[],
): TaskListChange[] {
  const column = board.columns.find(
    (candidate) => candidate.id === columnId && candidate.isFinal,
  );
  const members = new Set(column?.tasks.map((task) => task.id));
  if (
    !column ||
    new Set(ids).size !== ids.length ||
    ids.some((id) => !members.has(id))
  )
    throw new Error("The task list changed. Check the tasks before archiving.");
  return ids.map((taskId) => ({ taskId, intent: { status: "archived" } }));
}
