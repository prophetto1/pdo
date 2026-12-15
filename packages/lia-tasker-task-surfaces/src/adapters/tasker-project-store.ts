import { createStore } from "zustand/vanilla";
import type { ProjectWithTasks } from "../../donor/apps/web/src/types/project";
import { projectTaskSnapshotMatchesScope } from "../live/lib/project-task-query";
import type { TaskerViewMode } from "./tasker-view-preference";
import type { NativeTaskBoard } from "./native-task-surface";

export type TaskerProjectStoreScope = Readonly<{
  accountUserId: string | null;
  organizationPublicId: string;
  projectPublicId: string;
}>;
export const taskerProjectStoreKey = (scope: TaskerProjectStoreScope) =>
  JSON.stringify([
    scope.accountUserId,
    scope.organizationPublicId,
    scope.projectPublicId,
  ]);
export type TaskerProjectState = {
  project: ProjectWithTasks | NativeTaskBoard | undefined;
  setProject: (project: ProjectWithTasks | NativeTaskBoard | undefined) => void;
  localViewMode: TaskerViewMode | null;
  setLocalViewMode: (mode: TaskerViewMode) => void;
};

/** Pure allocation only: no subscriptions, storage or authority during rendering. */
export function createTaskerProjectStore(
  input: TaskerProjectStoreScope,
  localViewMode: TaskerViewMode | null = null,
) {
  const scope = Object.freeze({ ...input });
  let active = false;
  let generation = 0;
  const store = createStore<TaskerProjectState>()((set) => ({
    project: undefined,
    setProject(project) {
      if (
        !active ||
        (project !== undefined &&
          !projectTaskSnapshotMatchesScope(project, scope))
      )
        return;
      set({ project });
    },
    localViewMode,
    setLocalViewMode(mode) {
      if (active) set({ localViewMode: mode });
    },
  }));
  return Object.freeze({
    scope,
    store,
    activate() {
      if (!active) {
        active = true;
        generation++;
      }
    },
    deactivate() {
      if (!active) return;
      active = false;
      generation++;
      store.setState({ project: undefined });
    },
    capture() {
      const captured = generation;
      return () => active && captured === generation;
    },
  });
}
export type TaskerProjectStore = ReturnType<typeof createTaskerProjectStore>;
