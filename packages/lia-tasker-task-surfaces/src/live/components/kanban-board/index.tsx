import {
  closestCorners,
  DndContext,
  type DragEndEvent,
  type DragOverEvent,
  DragOverlay,
  type DragStartEvent,
  type DropAnimation,
  defaultDropAnimationSideEffects,
  KeyboardSensor,
  MouseSensor,
  TouchSensor,
  type UniqueIdentifier,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { produce } from "immer";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useUpdateTask } from "@/hooks/mutations/task/use-update-task";
import { useRegisterShortcuts } from "@/hooks/use-keyboard-shortcuts";
import useBulkSelectionStore from "@/store/bulk-selection";
import useProjectStore, { useProjectStoreApi } from "@/store/project";
import type { TaskerReadProject as ProjectWithTasks } from "../../../adapters/tasker-read-model";
import { isNativeTaskBoard } from "../../../adapters/tasker-read-model";
import { useNativeTaskSurface } from "../../../adapters/native-task-context";
import type { NativeTaskCommandState } from "../../../adapters/native-task-surface";
import { projectTaskSnapshotMatchesScope } from "../../lib/project-task-query";
import type Task from "@/types/task";
import BulkToolbar from "@/components/bulk-selection/bulk-toolbar";
import Column from "./column";
import TaskCard from "./task-card";

type KanbanBoardProps = {
  project: ProjectWithTasks;
  disableDragDrop?: boolean;
};

type PositionChange = { taskId: string; position: number; status?: string };
const subscribeNothing = () => () => undefined;
const noCommand = () => null;
const unresolved = (state: NativeTaskCommandState | null) =>
  state !== null && ["sending", "unknown", "retryable"].includes(state.phase);

function findColumnId(
  columns: ProjectWithTasks["columns"],
  id: string,
): string | null {
  if (columns.some((column) => column.id === id)) return id;
  return (
    columns.find((column) => column.tasks.some((task) => task.id === id))?.id ??
    null
  );
}

function KanbanBoard({
  project,
  disableDragDrop: disabled = false,
}: KanbanBoardProps) {
  const queryClient = useQueryClient();
  const { setProject } = useProjectStore();
  const projectStore = useProjectStoreApi();
  const native = useNativeTaskSurface();
  const pending = useSyncExternalStore(
    native?.commands.subscribe ?? subscribeNothing,
    () => native?.commands.getSnapshot("patch") ?? null,
    noCommand,
  );
  const savingRef = useRef(false);
  const [saving, setSaving] = useState(false);
  const [stoppedSave, setStoppedSave] = useState<{
    confirmed: number;
    commandId: string | null;
  } | null>(null);
  const stoppedSaveUnresolved =
    stoppedSave?.commandId === pending?.commandId && unresolved(pending);
  const saveMessage = stoppedSave
    ? `Reorder stopped after ${stoppedSave.confirmed} confirmed change${stoppedSave.confirmed === 1 ? "" : "s"}. ${stoppedSaveUnresolved ? "One save is unresolved; resolve it before continuing." : "Check the current task state before continuing."}`
    : null;
  const nativeBlocked = () =>
    Boolean(
      native &&
      (savingRef.current || unresolved(native.commands.getSnapshot("patch"))),
    );
  const disableDragDrop =
    disabled || Boolean(native && (saving || unresolved(pending)));
  const {
    setAvailableTasks,
    focusNext,
    focusPrevious,
    focusedTaskId,
    clearFocus,
  } = useBulkSelectionStore();
  const { mutate: updateTask } = useUpdateTask();
  const navigate = useNavigate();
  const [board, setBoard] = useState(project);
  const draggingRef = useRef(false);
  const previewBoardRef = useRef(project);
  const latestProjectRef = useRef(project);
  const [activeId, setActiveId] = useState<UniqueIdentifier | null>(null);

  latestProjectRef.current = project;

  const persistChanges = (
    changes: PositionChange[],
    preview: ProjectWithTasks,
  ) => {
    const current = projectStore.capture();
    if (
      !current() ||
      nativeBlocked() ||
      !projectTaskSnapshotMatchesScope(
        latestProjectRef.current,
        projectStore.scope,
      )
    )
      return;
    if (!changes.length) return;

    if (native) {
      savingRef.current = true;
      setSaving(true);
      setStoppedSave(null);
      previewBoardRef.current = preview;
      setBoard(preview);
      void (async () => {
        let confirmed = 0;
        try {
          for (const change of changes) {
            if (!current()) return;
            await native.commands.patch(change.taskId, {
              position: change.position,
              ...(change.status !== undefined ? { status: change.status } : {}),
            });
            if (!current()) return;
            confirmed++;
          }
        } catch {
          if (current()) {
            const failed = native.commands.getSnapshot("patch");
            setStoppedSave({
              confirmed,
              commandId: unresolved(failed)
                ? (failed?.commandId ?? null)
                : null,
            });
          }
        } finally {
          savingRef.current = false;
          if (current()) {
            previewBoardRef.current = latestProjectRef.current;
            setBoard(latestProjectRef.current);
            setSaving(false);
          }
        }
      })();
      return;
    }

    const original = projectStore.store.getState().project;
    if (
      !original ||
      isNativeTaskBoard(original) ||
      !projectTaskSnapshotMatchesScope(original, projectStore.scope)
    )
      return;
    const updates: Task[] = [];
    for (const change of changes) {
      const task = original.columns
        .flatMap((column) => column.tasks)
        .find((item) => item.id === change.taskId);
      if (
        !task ||
        task.projectId !== projectStore.scope.projectPublicId ||
        (change.status !== undefined &&
          !original.columns.some((column) => column.id === change.status))
      )
        return;
      updates.push({
        ...task,
        position: change.position,
        ...(change.status !== undefined ? { status: change.status } : {}),
      });
    }
    if (!current()) return;
    // Resolve full legacy records from the scoped store, never from the filtered
    // read projection. Keep records hidden by filters and their unrelated fields.
    const updated = produce(original, (draft) => {
      for (const update of updates) {
        const source = draft.columns.find((column) =>
          column.tasks.some((task) => task.id === update.id),
        );
        const destination = draft.columns.find(
          (column) => column.id === update.status,
        );
        if (!source || !destination) continue;
        const index = source.tasks.findIndex((task) => task.id === update.id);
        const [task] = source.tasks.splice(index, 1);
        task.status = update.status;
        task.position = update.position;
        destination.tasks.push(task);
      }
      for (const column of draft.columns)
        column.tasks.sort(
          (a, b) => (a.position ?? Infinity) - (b.position ?? Infinity),
        );
    });
    for (const update of updates) {
      if (!current()) return;
      updateTask(update);
    }
    if (!current()) return;
    previewBoardRef.current = preview;
    setBoard(preview);
    setProject(updated);
    void queryClient.invalidateQueries({
      queryKey: ["projects", original.workspaceId],
    });
  };

  useEffect(() => {
    if (draggingRef.current) return;
    previewBoardRef.current = project;
    setBoard(project);
  }, [project]);

  useEffect(() => {
    if (board?.columns) {
      const allTaskIds = board.columns.flatMap((column) =>
        column.tasks.map((task) => task.id),
      );
      setAvailableTasks(allTaskIds);
    }
  }, [board, setAvailableTasks]);

  useEffect(() => {
    clearFocus();
  }, [clearFocus]);

  useRegisterShortcuts({
    shortcuts: {
      j: () => {
        focusNext();
        const state = useBulkSelectionStore.getState();
        if (state.focusedTaskId) {
          navigate({ to: ".", search: { taskId: state.focusedTaskId } });
        }
      },
      k: () => {
        focusPrevious();
        const state = useBulkSelectionStore.getState();
        if (state.focusedTaskId) {
          navigate({ to: ".", search: { taskId: state.focusedTaskId } });
        }
      },
      Enter: () => {
        if (focusedTaskId && board) {
          navigate({
            to: "/dashboard/workspace/$workspaceId/project/$projectId/task/$taskId",
            params: {
              workspaceId: board.workspaceId,
              projectId: board.id,
              taskId: focusedTaskId,
            },
          });
        }
      },
    },
  });

  const sensors = useSensors(
    useSensor(MouseSensor, {
      activationConstraint: { distance: disableDragDrop ? 999999 : 8 },
    }),
    useSensor(TouchSensor, {
      activationConstraint: {
        delay: disableDragDrop ? 999999 : 250,
        tolerance: 10,
      },
    }),
    useSensor(KeyboardSensor),
  );

  const dropAnimation: DropAnimation = {
    sideEffects: defaultDropAnimationSideEffects({
      styles: {
        active: {
          opacity: "0.8",
        },
      },
    }),
    duration: 300,
    easing: "cubic-bezier(0.25, 0.46, 0.45, 0.94)",
  };

  const handleDragStart = (event: DragStartEvent) => {
    if (disableDragDrop || nativeBlocked()) return;
    draggingRef.current = true;
    previewBoardRef.current = latestProjectRef.current;
    setBoard(latestProjectRef.current);
    setActiveId(event.active.id);
  };

  const handleDragOver = (event: DragOverEvent) => {
    if (disableDragDrop || nativeBlocked()) return;

    const { active, over } = event;
    if (!over) return;

    const activeTaskId = String(active.id);
    const overId = String(over.id);

    const current = previewBoardRef.current;
    if (!current?.columns) return;

    const sourceColumnId = findColumnId(current.columns, activeTaskId);
    const destinationColumnId = findColumnId(current.columns, overId);
    if (
      !sourceColumnId ||
      !destinationColumnId ||
      sourceColumnId === destinationColumnId
    ) {
      return;
    }

    const next = produce(current, (draft) => {
      const sourceColumn = draft.columns.find(
        (column) => column.id === sourceColumnId,
      );
      const destinationColumn = draft.columns.find(
        (column) => column.id === destinationColumnId,
      );
      if (!sourceColumn || !destinationColumn?.id) return;
      const status = native ? destinationColumn.slug : destinationColumn.id;
      if (!status) return;

      const sourceIndex = sourceColumn.tasks.findIndex(
        (task) => task.id === activeTaskId,
      );
      if (sourceIndex < 0) return;

      const [task] = sourceColumn.tasks.splice(sourceIndex, 1);
      if (!task) return;
      task.status = status;

      if (overId === destinationColumn.id) {
        destinationColumn.tasks.push(task);
        return;
      }

      const overIndex = destinationColumn.tasks.findIndex(
        (candidate) => candidate.id === overId,
      );
      destinationColumn.tasks.splice(
        overIndex < 0 ? destinationColumn.tasks.length : overIndex + 1,
        0,
        task,
      );
    });

    previewBoardRef.current = next;
    setBoard(next);
  };

  const handleDragEnd = (event: DragEndEvent) => {
    setActiveId(null);
    draggingRef.current = false;
    if (nativeBlocked()) {
      previewBoardRef.current = latestProjectRef.current;
      setBoard(latestProjectRef.current);
      return;
    }
    const { active, over } = event;

    const currentProject = latestProjectRef.current;
    if (disableDragDrop || !over || !currentProject?.columns) {
      previewBoardRef.current = currentProject;
      setBoard(currentProject);
      return;
    }

    const activeTaskId = String(active.id);
    const overId = String(over.id);
    const sourceColumn = currentProject.columns.find((column) =>
      column.tasks.some((task) => task.id === activeTaskId),
    );
    const eventDestinationColumn = currentProject.columns.find(
      (column) =>
        column.id === overId || column.tasks.some((task) => task.id === overId),
    );
    const previewDestinationColumn = previewBoardRef.current.columns.find(
      (column) => column.tasks.some((task) => task.id === activeTaskId),
    );
    const destinationColumn =
      previewDestinationColumn &&
      previewDestinationColumn.id !== sourceColumn?.id
        ? currentProject.columns.find(
            (column) => column.id === previewDestinationColumn.id,
          )
        : eventDestinationColumn;

    if (
      !sourceColumn ||
      !destinationColumn?.id ||
      (native && !destinationColumn.slug)
    ) {
      previewBoardRef.current = currentProject;
      setBoard(currentProject);
      return;
    }

    const previewDestinationIndex =
      previewDestinationColumn &&
      previewDestinationColumn.id === destinationColumn.id
        ? previewDestinationColumn.tasks.findIndex(
            (task) => task.id === activeTaskId,
          )
        : -1;

    const changes: PositionChange[] = [];
    const updatedProject = produce(currentProject, (draft) => {
      const draftSourceColumn = draft.columns.find(
        (column) => column.id === sourceColumn.id,
      );
      const draftDestinationColumn = draft.columns.find(
        (column) => column.id === destinationColumn.id,
      );
      if (!draftSourceColumn || !draftDestinationColumn?.id) return;
      const destinationStatus = native
        ? draftDestinationColumn.slug
        : draftDestinationColumn.id;
      if (!destinationStatus) return;

      const sourceTaskIndex = draftSourceColumn.tasks.findIndex(
        (task) => task.id === activeTaskId,
      );
      const task = draftSourceColumn.tasks[sourceTaskIndex];
      if (!task || sourceTaskIndex < 0) return;

      if (
        draftSourceColumn.id === draftDestinationColumn.id &&
        overId === activeTaskId
      ) {
        return;
      }

      draftSourceColumn.tasks = draftSourceColumn.tasks.filter(
        (candidate) => candidate.id !== activeTaskId,
      );

      if (draftSourceColumn.id === draftDestinationColumn.id) {
        let destinationIndex = draftDestinationColumn.tasks.findIndex(
          (candidate) => candidate.id === overId,
        );
        if (sourceTaskIndex <= destinationIndex) {
          destinationIndex += 1;
        }
        draftDestinationColumn.tasks.splice(destinationIndex, 0, task);

        draftDestinationColumn.tasks.forEach((candidate, index) => {
          changes.push({ taskId: candidate.id, position: index });
        });
      } else {
        task.status = destinationStatus;
        const overIndex = draftDestinationColumn.tasks.findIndex(
          (candidate) => candidate.id === overId,
        );
        const destinationIndex =
          overId === activeTaskId && previewDestinationIndex >= 0
            ? Math.min(
                previewDestinationIndex,
                draftDestinationColumn.tasks.length,
              )
            : overId === draftDestinationColumn.id
              ? draftDestinationColumn.tasks.length
              : overIndex < 0
                ? draftDestinationColumn.tasks.length
                : overIndex + 1;

        draftDestinationColumn.tasks.splice(destinationIndex, 0, task);

        draftDestinationColumn.tasks.forEach((candidate, index) => {
          changes.push({
            taskId: candidate.id,
            status: destinationStatus,
            position: index,
          });
        });

        draftSourceColumn.tasks.forEach((candidate, index) => {
          changes.push({ taskId: candidate.id, position: index });
        });
      }
    });

    persistChanges(changes, updatedProject);
  };

  const handleDragCancel = () => {
    setActiveId(null);
    draggingRef.current = false;
    previewBoardRef.current = latestProjectRef.current;
    setBoard(latestProjectRef.current);
  };

  if (!board || !board?.columns) {
    return (
      <div
        className="flex h-full w-full flex-col bg-linear-to-b from-muted/25 to-background"
        data-tasker-board=""
      >
        <header className="mb-6 mt-6 space-y-6 shrink-0 px-6">
          <div className="flex items-center justify-between">
            <div className="w-48 h-8 bg-muted/50 rounded-md animate-pulse" />
          </div>
        </header>

        <div className="relative min-h-0 flex-1">
          <div className="flex h-full flex-1 gap-4 overflow-x-auto px-4 pb-4 md:px-5">
            {[...Array(4)].map((_, i) => (
              <div
                key={`kanban-column-skeleton-${
                  // biome-ignore lint/suspicious/noArrayIndexKey: It's a skeleton
                  i
                }`}
                className="h-full min-w-80 w-full flex-1 rounded-xl border border-border/70 bg-card"
              >
                <div className="px-4 py-3 flex items-center justify-between">
                  <div className="w-24 h-5 bg-muted/50 rounded animate-pulse" />
                  <div className="w-8 h-5 bg-muted/50 rounded animate-pulse" />
                </div>

                <div className="px-2 pb-4 flex flex-col gap-3 flex-1">
                  {[...Array(3)].map((_, j) => (
                    <div
                      key={`kanban-task-skeleton-${
                        // biome-ignore lint/suspicious/noArrayIndexKey: It's a skeleton
                        j
                      }`}
                      className="p-4 bg-card rounded-lg border border-border/50 animate-pulse"
                    >
                      <div className="space-y-3">
                        <div className="w-2/3 h-4 bg-muted/70 rounded" />
                        <div className="w-1/2 h-3 bg-muted/70 rounded" />
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    );
  }

  const activeTask = activeId
    ? board.columns
        .flatMap((column) => column.tasks)
        .find((task) => task.id === activeId)
    : null;

  return (
    <DndContext
      sensors={sensors}
      collisionDetection={closestCorners}
      onDragStart={handleDragStart}
      onDragOver={handleDragOver}
      onDragEnd={handleDragEnd}
      onDragCancel={handleDragCancel}
    >
      <div
        className="flex h-full w-full flex-col bg-linear-to-b from-muted/20 to-background"
        data-tasker-board=""
      >
        {saving ? (
          <p role="status" className="shrink-0 px-3 py-2 text-sm">
            Saving task order…
          </p>
        ) : null}
        {saveMessage ? (
          <p role="alert" className="shrink-0 px-3 py-2 text-sm">
            {saveMessage}
          </p>
        ) : null}
        <div className="min-h-0 flex-1 overflow-x-auto [-webkit-overflow-scrolling:touch]">
          <div className="flex h-full min-w-max gap-4 px-4 py-4 transition-all duration-200 ease-out md:px-5">
            {board.columns?.map((column) => (
              <div
                key={column.id}
                className="h-full max-w-96 min-w-80 shrink-0 flex-1"
              >
                <Column column={column} disableDragDrop={disableDragDrop} />
              </div>
            ))}
          </div>
        </div>
      </div>
      <DragOverlay dropAnimation={dropAnimation}>
        {activeTask ? (
          <div className="transform rotate-1 scale-[1.03] shadow-lg">
            <div className="ring-2 ring-ring/35 rounded-lg">
              <TaskCard task={activeTask} />
            </div>
          </div>
        ) : null}
      </DragOverlay>

      <BulkToolbar />
    </DndContext>
  );
}

export default KanbanBoard;
