import {
  type ComponentType,
  lazy,
  startTransition,
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import "../donor/apps/web/src/lib/i18n";
import { KeyboardShortcutsHelp } from "./live/components/keyboard-shortcuts-help";
import {
  KeyboardShortcutsProvider,
  useRegisterShortcuts,
} from "../donor/apps/web/src/hooks/use-keyboard-shortcuts";
import {
  TaskerProjectStoreProvider,
  useTaskerSurfaceViewMode,
} from "./adapters/tasker-project-store-context";
import { useUserPreferencesStore } from "./adapters/tasker-user-preferences";
import { shortcuts } from "./live/constants/shortcuts";
import {
  TaskerAuthProvider,
  type TaskerAuthOrganization,
} from "./adapters/tasker-auth";
import { TaskerAssetUploadProvider } from "./adapters/tasker-asset-upload";
import { createTaskerClient, type TaskerTransport } from "./adapters/tasker-client";
import { TaskerClientProvider } from "./adapters/tasker-client-context";
import { NativeTaskSurfaceProvider } from "./adapters/native-task-context";
import { NativeTaskReadBoundary } from "./live/components/task/native-task-read-state";
import {
  createTaskerSurfaceTransport,
  type TaskerServiceFailure,
} from "./adapters/tasker-service-transport";
import {
  type TaskerNavigateOptions,
  TaskerRouterProvider,
} from "./adapters/tasker-router";
import type { TaskerProjectTasksSurfaceProps, TaskerSurfaceView, TaskerSurfaceLayout } from "./project-tasks-contract";

export type { TaskerProjectTasksSurfaceProps, TaskerSurfaceView } from "./project-tasks-contract";

type DonorRouteModule = {
  Route: { options: { component: ComponentType } };
};

function TaskerViewShortcuts({
  changeView,
  setViewMode,
}: {
  changeView: (nextView: TaskerSurfaceView) => void;
  setViewMode: (mode: "board" | "list") => void;
}) {
  const shortcutConfig = useMemo(
    () => ({
      sequentialShortcuts: {
        [shortcuts.view.prefix]: {
          [shortcuts.view.board]: () => {
            setViewMode("board");
            changeView("board");
          },
          [shortcuts.view.list]: () => {
            setViewMode("list");
            changeView("list");
          },
          [shortcuts.view.backlog]: () => changeView("backlog"),
          [shortcuts.view.calendar]: () => changeView("calendar"),
          [shortcuts.view.gantt]: () => changeView("gantt"),
        },
      },
    }),
    [changeView, setViewMode],
  );

  useRegisterShortcuts(shortcutConfig);
  return null;
}

function lazyTaskerRoute(loader: () => Promise<DonorRouteModule>) {
  return lazy(async () => {
    const module = await loader();
    return { default: module.Route.options.component };
  });
}

const boardRouteLoader = () => import("./live/routes/board");
const backlogRouteLoader = () => import("./live/routes/backlog");
const calendarRouteLoader = () => import("./live/routes/calendar");
const ganttRouteLoader = () =>
  import("../donor/apps/web/src/routes/_layout/_authenticated/dashboard/workspace/$workspaceId/project/$projectId/gantt");
const expandedTaskRouteLoader = () =>
  import("../donor/apps/web/src/routes/_layout/_authenticated/dashboard/workspace/$workspaceId/project/$projectId/task/$taskId_");

const BoardRouteComponent = lazyTaskerRoute(boardRouteLoader);
const BacklogRouteComponent = lazyTaskerRoute(backlogRouteLoader);
const CalendarRouteComponent = lazyTaskerRoute(calendarRouteLoader);
const GanttRouteComponent = lazyTaskerRoute(ganttRouteLoader);
const ExpandedTaskRouteComponent = lazyTaskerRoute(expandedTaskRouteLoader);

/** Warm only the default Board module from project-navigation intent/idle time. */
export function preloadTaskerBoardRoute(): Promise<void> {
  return boardRouteLoader().then(() => undefined);
}

function routePath(
  view: TaskerSurfaceView,
  organizationPublicId: string | null,
  projectPublicId: string,
  taskId: string | undefined,
  expanded: boolean,
) {
  const workspaceId = organizationPublicId ?? "";
  if (expanded && taskId) {
    return `/dashboard/workspace/${workspaceId}/project/${projectPublicId}/task/${taskId}`;
  }
  const donorView = view === "list" ? "board" : view;
  return `/dashboard/workspace/${workspaceId}/project/${projectPublicId}/${donorView}`;
}

export function TaskerProjectTasksSurface(
  props: TaskerProjectTasksSurfaceProps,
) {
  const scope = {
    accountUserId: props.currentUser?.id ?? null,
    organizationPublicId: props.organizationPublicId ?? "",
    projectPublicId: props.projectPublicId,
  };
  const initialViewMode = props.surfaceLayout === "dock" ? "list"
    : props.routeOwnsViewMode ? (props.view === "list" ? "list" : "board")
      : null;
  return (
    <NativeTaskSurfaceProvider
      key={props.nativeTasks?.identity ?? "legacy"}
      value={props.nativeTasks}
      scope={scope}
    >
      <TaskerProjectStoreProvider
        scope={scope}
        localViewMode={initialViewMode}
      >
        <TaskerProjectTasksSurfaceBody {...props} />
      </TaskerProjectStoreProvider>
    </NativeTaskSurfaceProvider>
  );
}

function TaskerProjectTasksSurfaceBody({
  nativeTasks,
  className,
  currentUser,
  expanded = false,
  routeOwnsViewMode = false,
  membershipRole,
  invalidateCookieSession,
  members,
  onExpandedChange,
  onProjectTaskChange,
  onTaskIdChange,
  onViewChange,
  organizationName,
  organizationPublicId,
  projectPublicId,
  serviceBaseUrl,
  surfaceLayout = "default",
  taskId,
  transport,
  uploadTaskAsset,
  view,
  withCookieSession,
}: TaskerProjectTasksSurfaceProps) {
  const [activeView, setActiveView] = useState(view);
  const [activeTaskId, setActiveTaskId] = useState(taskId);
  const [isExpanded, setIsExpanded] = useState(expanded);
  const [serviceFailure, setServiceFailure] =
    useState<TaskerServiceFailure>(null);
  const mountedRef = useRef(true);
  const { setViewMode } = useTaskerSurfaceViewMode();

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    startTransition(() => setActiveView(view));
  }, [view]);
  useEffect(() => setActiveTaskId(taskId), [taskId]);
  useEffect(() => setIsExpanded(expanded), [expanded]);

  // Dock opens with view="list". List/board share the donor board host route;
  // the preference store decides which pane paints. Force list only when the
  // host surface is explicitly list — never force board while on /board, or
  // archive/refetch remounts wipe list preference back to board (#375 / #376).
  useLayoutEffect(() => {
    if (activeView === "list") {
      setViewMode("list");
    } else if (routeOwnsViewMode && activeView === "board") {
      setViewMode("board");
    }
  }, [activeView, routeOwnsViewMode, setViewMode]);

  useEffect(() => {
    if (activeView !== "list" || surfaceLayout === "dock" || routeOwnsViewMode) return;

    const applyListDefault = () => setViewMode("list");
    applyListDefault();

    const persistApi = useUserPreferencesStore.persist;
    if (!persistApi) return;

    const unsub = persistApi.onFinishHydration(applyListDefault);
    if (persistApi.hasHydrated()) {
      applyListDefault();
    }
    return unsub;
  }, [activeView, routeOwnsViewMode, setViewMode, surfaceLayout]);

  const scopedTransport = useMemo<TaskerTransport>(
    () =>
      createTaskerSurfaceTransport({
        isMounted: () => mountedRef.current,
        setServiceFailure,
        transport: transport ?? fetch,
      }),
    [transport],
  );

  const taskerClient = useMemo(
    () =>
      createTaskerClient({
        baseUrl: serviceBaseUrl,
        scope: {
          organizationPublicId,
          projectPublicId,
        },
        transport: scopedTransport,
        invalidateCookieSession,
        withCookieSession,
      }),
    [
      invalidateCookieSession,
      organizationPublicId,
      projectPublicId,
      scopedTransport,
      serviceBaseUrl,
      withCookieSession,
    ],
  );

  const changeTask = useCallback(
    (nextTaskId: string | undefined) => {
      setActiveTaskId(nextTaskId);
      onTaskIdChange?.(nextTaskId);
    },
    [onTaskIdChange],
  );

  const changeExpanded = useCallback(
    (nextExpanded: boolean) => {
      setIsExpanded(nextExpanded);
      onExpandedChange?.(nextExpanded);
    },
    [onExpandedChange],
  );

  const changeView = useCallback(
    (nextView: TaskerSurfaceView) => {
      setActiveView(nextView);
      changeExpanded(false);
      onViewChange?.(nextView);
    },
    [changeExpanded, onViewChange],
  );

  const navigate = useCallback(
    (input: TaskerNavigateOptions | string) => {
      if (typeof input === "string") return;

      if (input.search !== undefined) {
        const previous = { taskId: activeTaskId };
        const nextSearch =
          typeof input.search === "function"
            ? input.search(previous)
            : input.search;
        changeTask(nextSearch.taskId);
      }

      const to = input.to ?? "";
      if (to.includes("/task/")) {
        const nextTaskId = input.params?.taskId ?? activeTaskId;
        const nextProjectId = input.params?.projectId;
        if (nextTaskId && nextProjectId && nextProjectId !== projectPublicId) {
          onProjectTaskChange(nextProjectId, nextTaskId);
          return;
        }
        changeTask(nextTaskId);
        if (!isExpanded) {
          changeExpanded(true);
        }
        return;
      }
      // Leaving full-page task: always collapse, then switch view.
      // (Host route may report view="board" while expanded — still must collapse.)
      if (to.endsWith("/backlog")) {
        changeTask(undefined);
        changeExpanded(false);
        changeView("backlog");
        return;
      }
      if (to.endsWith("/calendar")) {
        changeTask(undefined);
        changeExpanded(false);
        changeView("calendar");
        return;
      }
      if (to.endsWith("/gantt")) {
        changeTask(undefined);
        changeExpanded(false);
        changeView("gantt");
        return;
      }
      if (to.endsWith("/board") || to.endsWith("/list")) {
        changeTask(undefined);
        changeExpanded(false);
        const list = to.endsWith("/list") || (!routeOwnsViewMode && activeView === "list");
        changeView(list ? "list" : "board");
        return;
      }
    },
    [
      activeTaskId,
      activeView,
      changeExpanded,
      changeTask,
      changeView,
      isExpanded,
      onProjectTaskChange,
      projectPublicId,
      routeOwnsViewMode,
    ],
  );

  const routerValue = useMemo(
    () => ({
      params: {
        workspaceId: organizationPublicId ?? "",
        projectId: projectPublicId,
        taskId: activeTaskId,
      },
      pathname: routePath(
        activeView,
        organizationPublicId,
        projectPublicId,
        activeTaskId,
        isExpanded,
      ),
      search: { taskId: activeTaskId },
      surfaceLayout,
      navigate,
    }),
    [
      activeTaskId,
      activeView,
      isExpanded,
      navigate,
      organizationPublicId,
      projectPublicId,
      surfaceLayout,
    ],
  );

  const organization = useMemo<TaskerAuthOrganization | null>(() => {
    if (!organizationPublicId) return null;
    return {
      id: organizationPublicId,
      name: organizationName?.trim() || organizationPublicId,
      slug: organizationPublicId,
    };
  }, [organizationName, organizationPublicId]);

  let RouteComponent: ComponentType = BoardRouteComponent;
  if (isExpanded && activeTaskId) {
    RouteComponent = ExpandedTaskRouteComponent;
  } else if (activeView === "backlog") {
    RouteComponent = BacklogRouteComponent;
  } else if (activeView === "calendar") {
    RouteComponent = CalendarRouteComponent;
  } else if (activeView === "gantt") {
    RouteComponent = GanttRouteComponent;
  }

  if (serviceFailure && !nativeTasks) {
    return (
      <div
        className={className ?? "h-full min-h-0 w-full"}
        data-lia-tasker-unavailable={serviceFailure}
      >
        <div className="flex h-full min-h-0 w-full flex-col items-center justify-center gap-3 px-6 text-center text-sm text-muted-foreground">
          <p>
            {serviceFailure === "authorization"
              ? "Tasks are unavailable because the task service did not accept the current Lia session."
              : "Tasks are unavailable because the task service could not be reached."}
          </p>
          <button
            className="rounded-md border border-border bg-background px-3 py-1.5 text-xs font-medium text-foreground hover:bg-accent"
            data-lia-tasker-retry=""
            onClick={() => {
              setServiceFailure(null);
            }}
            type="button"
          >
            Try again
          </button>
        </div>
      </div>
    );
  }

  const route = (
    <Suspense
      fallback={
        <div
          aria-live="polite"
          className="flex h-full min-h-0 items-center justify-center text-sm text-muted-foreground"
        >
          Loading tasks...
        </div>
      }
    >
      <RouteComponent />
    </Suspense>
  );

  return (
    <div
      className={className ?? "h-full min-h-0 w-full"}
      data-lia-tasker-code-port=""
      data-tasker-surface-layout={surfaceLayout}
      data-tasker-surface-view={
        isExpanded && activeTaskId ? "expanded" : activeView
      }
    >
      <TaskerClientProvider client={taskerClient}>
        <TaskerAssetUploadProvider uploader={uploadTaskAsset ?? null}>
          <KeyboardShortcutsProvider>
            <TaskerViewShortcuts
              changeView={changeView}
              setViewMode={setViewMode}
            />
            <KeyboardShortcutsHelp />
            <TaskerAuthProvider
              membershipRole={membershipRole}
              members={members}
              organization={organization}
              user={currentUser}
            >
              <TaskerRouterProvider value={routerValue}>
                {nativeTasks ? (
                  <NativeTaskReadBoundary
                    projectId={projectPublicId}
                    taskId={activeTaskId}
                    onOpenTask={changeTask}
                    showUnmapped={!isExpanded}
                    serviceFailure={serviceFailure}
                  >
                    {route}
                  </NativeTaskReadBoundary>
                ) : (
                  route
                )}
              </TaskerRouterProvider>
            </TaskerAuthProvider>
          </KeyboardShortcutsProvider>
        </TaskerAssetUploadProvider>
      </TaskerClientProvider>
    </div>
  );
}
