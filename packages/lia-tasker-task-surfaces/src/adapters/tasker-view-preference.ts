export type TaskerViewMode = "board" | "list" | "split";

export const DEFAULT_TASKER_VIEW_MODE: TaskerViewMode = "list";
export const TASKER_USER_PREFERENCES_VERSION = 1;

export const migrateTaskerUserPreferences = (
  persistedState: unknown,
  version: number,
): Record<string, unknown> => {
  const preferences =
    persistedState && typeof persistedState === "object"
      ? (persistedState as Record<string, unknown>)
      : {};

  return {
    ...preferences,
    ...(version < TASKER_USER_PREFERENCES_VERSION
      ? { viewMode: DEFAULT_TASKER_VIEW_MODE }
      : {}),
  };
};
