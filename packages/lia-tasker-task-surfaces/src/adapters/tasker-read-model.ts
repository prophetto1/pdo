import type Task from "../../donor/apps/web/src/types/task";
import type { ProjectWithTasks } from "../../donor/apps/web/src/types/project";
import type { NativeTaskBoard, NativeTaskSummary } from "./native-task-surface";

/** Read presentation only; never pass this union to a legacy mutation. */
export type TaskerReadTask = Readonly<Task | NativeTaskSummary>;
export type TaskerReadProject = Readonly<{
  id?: string;
  workspaceId?: string;
  name?: string;
  slug?: string;
  columns: ReadonlyArray<
    Readonly<{
      id?: string;
      slug?: string;
      name?: string;
      icon?: string | null;
      isFinal?: boolean;
      tasks: ReadonlyArray<TaskerReadTask>;
    }>
  >;
  plannedTasks: ReadonlyArray<TaskerReadTask>;
  archivedTasks: ReadonlyArray<TaskerReadTask>;
}>;

/** Defensive legacy-writer exclusion, not a source of authentication/dispatch. */
export function isNativeTaskBoard(
  value: ProjectWithTasks | NativeTaskBoard,
): value is NativeTaskBoard {
  return Object.hasOwn(value, "unmappedTasks") && Object.hasOwn(value, "total");
}
