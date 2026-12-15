import type { NativeTaskSurface } from "./adapters/native-task-surface";
import type { TaskerCookieSession, TaskerTransport } from "./adapters/tasker-client";

export type TaskerAuthUser = {
  id: string;
  name?: string | null;
  email?: string | null;
  image?: string | null;
};

export type TaskerMembershipRole = "owner" | "editor" | "viewer";

export type TaskerAuthMember = {
  id: string;
  role: TaskerMembershipRole;
  userId: string;
  user: TaskerAuthUser;
};

export type TaskerAssetUploadInput = {
  taskId: string;
  surface: TaskerAssetUploadSurface;
  file: File;
};

export type TaskerAssetUploadSurface = "description" | "comment";
export type TaskerAssetUploadHandler = (input: TaskerAssetUploadInput) => Promise<{ url: string }>;

export type TaskerSurfaceLayout = "default" | "dock";
export type TaskerSurfaceView = "board" | "list" | "backlog" | "calendar" | "gantt";

export type TaskerProjectTasksSurfaceProps = {
  nativeTasks?: NativeTaskSurface;
  className?: string;
  currentUser?: TaskerAuthUser | null;
  expanded?: boolean;
  routeOwnsViewMode?: boolean;
  membershipRole?: TaskerMembershipRole | null;
  invalidateCookieSession?: () => void;
  members?: TaskerAuthMember[];
  onExpandedChange?: (expanded: boolean) => void;
  onProjectTaskChange: (projectPublicId: string, taskId: string) => void;
  onTaskIdChange?: (taskId: string | undefined) => void;
  onViewChange?: (view: TaskerSurfaceView) => void;
  organizationName?: string | null;
  organizationPublicId: string | null;
  projectPublicId: string;
  serviceBaseUrl?: string | null;
  surfaceLayout?: TaskerSurfaceLayout;
  taskId?: string;
  transport?: TaskerTransport;
  uploadTaskAsset?: TaskerAssetUploadHandler;
  view: TaskerSurfaceView;
  withCookieSession?: TaskerCookieSession;
};
