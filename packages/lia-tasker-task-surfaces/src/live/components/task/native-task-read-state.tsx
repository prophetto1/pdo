import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { useParams } from "../../../adapters/tasker-router";
import { useNativeTaskSurface } from "../../../adapters/native-task-context";
import type { TaskerServiceFailure } from "../../../adapters/tasker-service-transport";
import useGetTask from "../../hooks/queries/task/use-get-task";
import { NativeTaskSaveState } from "./native-task-save-state";

type ReadState = {
  data: unknown;
  isPending: boolean;
  isError: boolean;
  refetch: () => Promise<unknown>;
};

export function NativeTaskQueryNotice({
  label,
  query,
}: {
  label: "Tasks" | "Task" | "Activity";
  query: ReadState;
}) {
  if (query.data === undefined && query.isPending) {
    return (
      <p role="status" className="px-3 py-2 text-sm text-muted-foreground">
        Loading {label.toLowerCase()}…
      </p>
    );
  }
  if (!query.isError) return null;
  return (
    <div
      role="alert"
      className="flex shrink-0 items-center gap-3 border-b border-border px-3 py-2 text-sm"
    >
      <p>
        {query.data === undefined
          ? `${label} could not be loaded.`
          : `${label} could not be refreshed. Previously loaded data is shown.`}
      </p>
      <button
        type="button"
        className="shrink-0 rounded border border-border px-2 py-1"
        onClick={() => {
          void query.refetch();
        }}
      >
        Retry {label.toLowerCase()}
      </button>
    </div>
  );
}

export function NativeTaskCompatibilityNotice({
  failure,
}: {
  failure: TaskerServiceFailure;
}) {
  if (!failure) return null;
  return (
    <p
      role="status"
      className="shrink-0 border-b border-border px-3 py-2 text-sm text-muted-foreground"
      data-native-task-compatibility-failure={failure}
    >
      {failure === "authorization"
        ? "Some task features could not confirm your access. Your current task view and unsaved input have been kept."
        : "Some task features are temporarily unavailable. Your current task view and unsaved input have been kept."}
    </p>
  );
}

/** Hide unconfirmed empty views without replacing their mounted forms. */
export function NativeTaskReadBoundary({
  children,
  projectId,
  taskId,
  onOpenTask,
  showUnmapped = true,
  serviceFailure,
}: {
  children: ReactNode;
  projectId: string;
  taskId?: string;
  onOpenTask?: (taskId: string) => void;
  showUnmapped?: boolean;
  serviceFailure: TaskerServiceFailure;
}) {
  const params = useParams();
  const native = useNativeTaskSurface({
    organizationPublicId: params.workspaceId,
    projectPublicId: params.projectId,
  });
  if (!native || native.scope.projectPublicId !== projectId) {
    throw new Error("Native task reads require the matching Lia capability.");
  }
  const board = useQuery({
    ...native.queries.board(),
    structuralSharing: false,
  });
  const task = useGetTask(taskId ?? "");
  const data = board.data;
  const unmapped = data?.unmappedTasks ?? [];
  const unavailable = data === undefined;
  return (
    <div className="flex h-full min-h-0 flex-col" data-native-task-reads="">
      <NativeTaskCompatibilityNotice failure={serviceFailure} />
      <NativeTaskSaveState />
      <NativeTaskQueryNotice label="Tasks" query={board} />
      {taskId ? <NativeTaskQueryNotice label="Task" query={task} /> : null}
      {data && "total" in data && data.total === 0 ? (
        <p
          role="status"
          className="shrink-0 px-3 py-2 text-sm text-muted-foreground"
        >
          No tasks in this project.
        </p>
      ) : null}
      {showUnmapped && unmapped.length > 0 ? (
        <section
          aria-label="Tasks with unmapped statuses"
          className="max-h-48 shrink-0 overflow-y-auto border-b border-border px-3 py-2"
        >
          <h2 className="text-sm font-medium">
            Tasks with unmapped statuses ({unmapped.length})
          </h2>
          <ul>
            {unmapped.map((item) => (
              <li
                key={item.id}
                className="flex items-center gap-2 py-1 text-sm"
              >
                <button
                  type="button"
                  className="text-left underline-offset-2 hover:underline"
                  onClick={() => onOpenTask?.(item.id)}
                >
                  {item.title}
                </button>
                <span className="text-xs text-muted-foreground">
                  {item.status}
                </span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <div
        className="min-h-0 flex-1"
        data-native-task-content=""
        hidden={unavailable}
        style={unavailable ? { display: "none" } : undefined}
      >
        {children}
      </div>
    </div>
  );
}
