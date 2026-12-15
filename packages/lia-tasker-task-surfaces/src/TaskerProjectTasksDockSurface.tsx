import { useQueryClient } from "@tanstack/react-query";
import { useProjectWebSocket } from "./live/hooks/use-project-websocket";
import { useWorkspacePermission } from "./live/hooks/use-workspace-permission";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import "../donor/apps/web/src/lib/i18n";
import CreateTaskModal from "../donor/apps/web/src/components/shared/modals/create-task-modal";
import { KeyboardShortcutsProvider } from "../donor/apps/web/src/hooks/use-keyboard-shortcuts";
import useProjectStore, {
  TaskerProjectStoreProvider,
} from "./adapters/tasker-project-store-context";
import {
  NativeTaskSurfaceProvider,
  useNativeTaskSurface,
} from "./adapters/native-task-context";
import type { NativeTaskSurface } from "./adapters/native-task-surface";
import { NativeTaskReadBoundary } from "./live/components/task/native-task-read-state";
import {
  TaskerAuthProvider,
  type TaskerAuthMember,
  type TaskerAuthOrganization,
  type TaskerAuthUser,
  type TaskerMembershipRole,
} from "./adapters/tasker-auth";
import {
  TaskerAssetUploadProvider,
  type TaskerAssetUploadHandler,
} from "./adapters/tasker-asset-upload";
import {
  createTaskerClient,
  type TaskerTransport,
} from "./adapters/tasker-client";
import { TaskerClientProvider } from "./adapters/tasker-client-context";
import {
  createTaskerSurfaceTransport,
  type TaskerServiceFailure,
} from "./adapters/tasker-service-transport";
import {
  type TaskerNavigateOptions,
  TaskerRouterProvider,
  useParams,
} from "./adapters/tasker-router";
import { useGetTasks } from "./live/hooks/queries/task/use-get-tasks";
import { projectTaskQueryKey } from "./live/lib/project-task-query";

const DOCK_TASK_LIMIT = 20;

export type TaskerProjectTasksDockSurfaceProps = {
  nativeTasks?: NativeTaskSurface;
  className?: string;
  currentUser?: TaskerAuthUser | null;
  membershipRole?: TaskerMembershipRole | null;
  members?: TaskerAuthMember[];
  onOpenTasks?: () => void;
  organizationName?: string | null;
  organizationPublicId: string | null;
  projectPublicId: string;
  serviceBaseUrl?: string | null;
  transport?: TaskerTransport;
  uploadTaskAsset?: TaskerAssetUploadHandler;
};

type DockTaskRow = {
  id: string;
  title: string;
  number: number | null;
  status: string;
  priority: string | null;
  updatedAt: string | null;
};

type DockSourceTask = {
  id: string;
  title: string;
  number: number | null;
  status: string;
  priority: string | null;
  createdAt?: string | null;
  updatedAt?: string | null;
};

function flattenProjectTasks(
  project:
    | {
        columns?: ReadonlyArray<{
          id?: string;
          slug?: string;
          tasks: ReadonlyArray<DockSourceTask>;
        }>;
        plannedTasks?: ReadonlyArray<DockSourceTask>;
        unmappedTasks?: ReadonlyArray<DockSourceTask>;
      }
    | undefined
    | null,
): DockTaskRow[] {
  if (!project) return [];
  const rows: DockTaskRow[] = [];
  for (const column of project.columns ?? []) {
    for (const task of column.tasks ?? []) {
      rows.push({
        id: task.id,
        title: task.title?.trim() || "Untitled task",
        number: task.number ?? null,
        status: task.status ?? column.slug ?? column.id ?? "task",
        priority: task.priority ?? null,
        updatedAt: task.updatedAt ?? task.createdAt ?? null,
      });
    }
  }
  for (const task of [
    ...(project.plannedTasks ?? []),
    ...(project.unmappedTasks ?? []),
  ]) {
    rows.push({
      id: task.id,
      title: task.title?.trim() || "Untitled task",
      number: task.number ?? null,
      status: task.status ?? "planned",
      priority: task.priority ?? null,
      updatedAt: task.updatedAt ?? task.createdAt ?? null,
    });
  }
  rows.sort((a, b) => {
    const aTime = a.updatedAt ? Date.parse(a.updatedAt) : 0;
    const bTime = b.updatedAt ? Date.parse(b.updatedAt) : 0;
    return bTime - aTime;
  });
  return rows;
}

function formatStatusLabel(status: string): string {
  const cleaned = status.trim();
  if (!cleaned) return "Task";
  return cleaned
    .split(/[-_\s]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function DockTasksBody({
  onOpenTasks,
  projectPublicId,
}: {
  onOpenTasks?: () => void;
  projectPublicId: string;
}) {
  const queryClient = useQueryClient();
  const native = useNativeTaskSurface();
  const { workspaceId } = useParams();
  const { canCreateTasks } = useWorkspacePermission();
  useProjectWebSocket(projectPublicId);
  const { data, error, isLoading } = useGetTasks(projectPublicId);
  const { project, setProject } = useProjectStore();
  const [isCreateOpen, setIsCreateOpen] = useState(false);

  useEffect(() => {
    if (data) {
      setProject(data);
    }
  }, [data, setProject]);

  const rows = useMemo(
    () => flattenProjectTasks(project ?? data).slice(0, DOCK_TASK_LIMIT),
    [data, project],
  );
  const totalCount = useMemo(
    () => flattenProjectTasks(project ?? data).length,
    [data, project],
  );

  const handleCloseCreate = useCallback(() => {
    setIsCreateOpen(false);
    void queryClient.invalidateQueries({
      exact: true,
      queryKey: projectTaskQueryKey({
        organizationPublicId: workspaceId,
        projectPublicId,
      }),
    });
  }, [projectPublicId, queryClient, workspaceId]);

  if (!native && isLoading && !data) {
    return (
      <div
        aria-live="polite"
        className="flex h-full min-h-0 items-center justify-center px-3 text-sm text-muted-foreground"
        data-lia-tasker-dock-loading=""
      >
        Loading tasks…
      </div>
    );
  }

  if (!native && error) {
    return (
      <div
        className="flex h-full min-h-0 items-center justify-center px-3 text-center text-sm text-muted-foreground"
        data-lia-tasker-dock-error=""
      >
        Tasks could not be loaded for this project.
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col" data-lia-tasker-dock-body="">
      <div
        className="flex shrink-0 items-center gap-1.5 border-b border-border px-2 py-1.5"
        data-lia-tasker-dock-chrome=""
      >
        {canCreateTasks() && <button
          className="inline-flex h-6 items-center rounded-md px-1.5 text-[11px] font-medium ring-1 ring-border/80 hover:bg-muted"
          onClick={() => setIsCreateOpen(true)}
          type="button"
        >
          New
        </button>}
        {onOpenTasks ? (
          <button
            className="ml-auto inline-flex h-6 items-center rounded-md px-1.5 text-[11px] font-medium text-muted-foreground hover:bg-muted hover:text-foreground"
            onClick={onOpenTasks}
            type="button"
          >
            Open Tasks
          </button>
        ) : null}
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        {rows.length === 0 ? (
          <div className="grid h-full place-items-center px-4 text-center text-sm text-muted-foreground">
            No tasks yet. Create one with New.
          </div>
        ) : (
          <ul className="divide-y divide-border" data-lia-tasker-dock-list="">
            {rows.map((task) => (
              <li
                className="flex items-start gap-2 px-3 py-2 text-[13px]"
                key={task.id}
              >
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium text-foreground">
                    {task.title}
                  </div>
                  <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                    <span>{formatStatusLabel(task.status)}</span>
                    {task.priority && task.priority !== "no-priority" ? (
                      <span>· {formatStatusLabel(task.priority)}</span>
                    ) : null}
                    {task.number != null ? <span>· #{task.number}</span> : null}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>

      {totalCount > DOCK_TASK_LIMIT && onOpenTasks ? (
        <div className="shrink-0 border-t border-border px-3 py-2 text-center text-[11px] text-muted-foreground">
          Showing {DOCK_TASK_LIMIT} of {totalCount}.{" "}
          <button
            className="font-medium text-foreground underline-offset-2 hover:underline"
            onClick={onOpenTasks}
            type="button"
          >
            View all
          </button>
        </div>
      ) : null}

      <CreateTaskModal
        open={isCreateOpen}
        projectId={projectPublicId}
        status="to-do"
        onClose={handleCloseCreate}
      />
    </div>
  );
}

export function TaskerProjectTasksDockSurface(
  props: TaskerProjectTasksDockSurfaceProps,
) {
  const scope = {
    accountUserId: props.currentUser?.id ?? null,
    organizationPublicId: props.organizationPublicId ?? "",
    projectPublicId: props.projectPublicId,
  };
  return (
    <NativeTaskSurfaceProvider
      key={props.nativeTasks?.identity ?? "legacy"}
      value={props.nativeTasks}
      scope={scope}
    >
      <TaskerProjectStoreProvider scope={scope} localViewMode="list">
        <TaskerProjectTasksDockBody {...props} />
      </TaskerProjectStoreProvider>
    </NativeTaskSurfaceProvider>
  );
}

function TaskerProjectTasksDockBody({
  nativeTasks,
  className,
  currentUser,
  membershipRole,
  members,
  onOpenTasks,
  organizationName,
  organizationPublicId,
  projectPublicId,
  serviceBaseUrl,
  transport,
  uploadTaskAsset,
}: TaskerProjectTasksDockSurfaceProps) {
  // Ambient app QueryClient only — no nested provider (same as full tasks surface).
  const [serviceFailure, setServiceFailure] =
    useState<TaskerServiceFailure>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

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
      }),
    [organizationPublicId, projectPublicId, scopedTransport, serviceBaseUrl],
  );

  const navigate = useCallback((_input: TaskerNavigateOptions | string) => {
    // Dock is ambient — navigation stays with the host Open Tasks control.
  }, []);

  const routerValue = useMemo(
    () => ({
      params: {
        workspaceId: organizationPublicId ?? "",
        projectId: projectPublicId,
        taskId: undefined as string | undefined,
      },
      pathname: `/dashboard/workspace/${organizationPublicId ?? ""}/project/${projectPublicId}/board`,
      search: { taskId: undefined as string | undefined },
      navigate,
    }),
    [navigate, organizationPublicId, projectPublicId],
  );

  const organization = useMemo<TaskerAuthOrganization | null>(() => {
    if (!organizationPublicId) return null;
    return {
      id: organizationPublicId,
      name: organizationName?.trim() || organizationPublicId,
      slug: organizationPublicId,
    };
  }, [organizationName, organizationPublicId]);

  if (serviceFailure && !nativeTasks) {
    return (
      <div
        className={className ?? "h-full min-h-0 w-full"}
        data-lia-tasker-dock-unavailable={serviceFailure}
      >
        <div className="flex h-full min-h-0 w-full flex-col items-center justify-center gap-3 px-4 text-center text-sm text-muted-foreground">
          <p>
            {serviceFailure === "authorization"
              ? "Tasks are unavailable because the task service did not accept the current Lia session."
              : "Tasks are unavailable because the task service could not be reached."}
          </p>
          <button
            className="rounded-md border border-border bg-background px-3 py-1.5 text-xs font-medium text-foreground hover:bg-accent"
            data-lia-tasker-dock-retry=""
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

  const content = (
    <DockTasksBody
      projectPublicId={projectPublicId}
      onOpenTasks={onOpenTasks}
    />
  );

  return (
    <div
      className={className ?? "h-full min-h-0 w-full"}
      data-lia-tasker-dock-surface=""
    >
      <TaskerClientProvider client={taskerClient}>
        <TaskerAssetUploadProvider uploader={uploadTaskAsset ?? null}>
          <KeyboardShortcutsProvider>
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
                    showUnmapped={false}
                    serviceFailure={serviceFailure}
                  >
                    {content}
                  </NativeTaskReadBoundary>
                ) : (
                  content
                )}
              </TaskerRouterProvider>
            </TaskerAuthProvider>
          </KeyboardShortcutsProvider>
        </TaskerAssetUploadProvider>
      </TaskerClientProvider>
    </div>
  );
}
