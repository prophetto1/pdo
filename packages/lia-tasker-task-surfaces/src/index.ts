export {
  preloadTaskerBoardRoute,
  TaskerProjectTasksSurface,
  type TaskerProjectTasksSurfaceProps,
  type TaskerSurfaceView,
} from "./TaskerProjectTasksSurface";
export {
  ProjectNotesSurface,
  type ProjectNotesSurfaceProps,
} from "./ProjectNotesSurface";
export {
  TaskerProjectTasksDockSurface,
  type TaskerProjectTasksDockSurfaceProps,
} from "./TaskerProjectTasksDockSurface";
export {
  configureTaskerClient,
  type TaskerCookieSession,
  type TaskerRequestScope,
  type TaskerTransport,
} from "./adapters/tasker-client";
export {
  TaskerRouterProvider,
  type TaskerNavigateOptions,
  type TaskerRouteParams,
  type TaskerSearch,
} from "./adapters/tasker-router";
export {
  TaskerNoteComposerModal,
  type TaskerNoteComposerModalProps,
  type TaskerNoteComposerNote,
  type TaskerNoteComposerSubmitInput,
} from "./TaskerNoteComposerModal";
export {
  projectNotesQueryKey,
  type ProjectNotesQueryKey,
} from "./project-notes-query-key";
export {
  BOARD_DEPTH_NON_BOARD_MARKERS,
  evaluateKanbanBoardDepthContract,
  formatBoardDepthFailures,
  kanbanBoardDepthContractPasses,
  type BoardDepthFinding,
  type BoardDepthSources,
} from "./kanban-board-depth-contract";
export type { TaskerAuthUser } from "./adapters/tasker-auth";
export type {
  NativeTaskSurface,
  NativeTaskSurfaceScope,
  NativeTaskSummary,
  NativeTaskDetail,
  NativeTaskBoard,
  NativeTaskActivity,
  NativeTaskActivityCollection,
  NativeTaskCreateIntent,
  NativeTaskPatchIntent,
  NativeTaskOperation,
  NativeTaskCommandMetadata,
  NativeTaskCommandOptions,
  NativeTaskCommandState,
  NativeTaskSaveReceipt,
  NativeTaskQuery,
} from "./adapters/native-task-surface";
export { useUserPreferencesStore as useTaskerUserPreferencesStore } from "./adapters/tasker-user-preferences";
