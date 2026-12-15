import {
  createContext,
  useContext,
  useLayoutEffect,
  useState,
  type ReactNode,
} from "react";
import { useStore } from "zustand";
import {
  createTaskerProjectStore,
  taskerProjectStoreKey,
  type TaskerProjectState,
  type TaskerProjectStore,
  type TaskerProjectStoreScope,
} from "./tasker-project-store";
import { useUserPreferencesStore } from "./tasker-user-preferences";
import type { TaskerViewMode } from "./tasker-view-preference";

const ProjectStoreContext = createContext<TaskerProjectStore | null>(null);

export function TaskerProjectStoreProvider(props: {
  scope: TaskerProjectStoreScope;
  children: ReactNode;
  localViewMode?: TaskerViewMode | null;
}) {
  return (
    <ProjectStoreLifetime key={taskerProjectStoreKey(props.scope)} {...props} />
  );
}

function ProjectStoreLifetime({
  scope,
  localViewMode = null,
  children,
}: {
  scope: TaskerProjectStoreScope;
  children: ReactNode;
  localViewMode?: TaskerViewMode | null;
}) {
  const [owned] = useState(() =>
    createTaskerProjectStore(scope, localViewMode),
  );
  useLayoutEffect(() => {
    owned.activate();
    return owned.deactivate;
  }, [owned]);
  return (
    <ProjectStoreContext.Provider value={owned}>
      {children}
    </ProjectStoreContext.Provider>
  );
}

export function useProjectStoreApi() {
  const owned = useContext(ProjectStoreContext);
  if (!owned)
    throw new Error("Task presentation requires TaskerProjectStoreProvider.");
  return owned;
}
const identity = (state: TaskerProjectState) => state;
export default function useProjectStore(): TaskerProjectState;
export default function useProjectStore<T>(
  selector: (state: TaskerProjectState) => T,
): T;
export default function useProjectStore<T>(
  selector?: (state: TaskerProjectState) => T,
) {
  const owned = useProjectStoreApi();
  return useStore(
    owned.store,
    selector ?? (identity as (state: TaskerProjectState) => T),
  );
}

/** Dock choice is local; ordinary full-view choices keep the existing persisted policy. */
export function useTaskerSurfaceViewMode() {
  const localViewMode = useProjectStore((state) => state.localViewMode);
  const setLocalViewMode = useProjectStore((state) => state.setLocalViewMode);
  const savedViewMode = useUserPreferencesStore((state) => state.viewMode);
  const setSavedViewMode = useUserPreferencesStore(
    (state) => state.setViewMode,
  );
  return {
    viewMode: localViewMode ?? savedViewMode,
    setViewMode: localViewMode === null ? setSavedViewMode : setLocalViewMode,
  };
}
