// @ts-nocheck
import {
  closestCorners,
  DndContext,
  type DragEndEvent,
  type DragOverEvent,
  DragOverlay,
  type DragStartEvent,
  KeyboardSensor,
  MouseSensor,
  TouchSensor,
  type UniqueIdentifier,
  useDroppable,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import { snapCenterToCursor } from "@dnd-kit/modifiers";
import {
  SortableContext,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { useNavigate } from "@tanstack/react-router";
import { produce } from "immer";
import { Archive, ChevronRight, Flag, SquarePlus } from "@tasker/icons";
import { memo, useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { priorityColorsTaskCard } from "@/constants/priority-colors";
import { useUpdateTask } from "@/hooks/mutations/task/use-update-task";
import { useRegisterShortcuts } from "@/hooks/use-keyboard-shortcuts";
import { cn } from "@/lib/cn";
import { getColumnIcon } from "@/lib/column";
import { toast } from "@/lib/toast";
import useBulkSelectionStore from "@/store/bulk-selection";
import useProjectStore from "@/store/project";
import type { TaskerReadProject as ProjectWithTasks } from "../../../adapters/tasker-read-model";
import BulkToolbar from "@/components/bulk-selection/bulk-toolbar";
import { ArchiveTasksModal } from "@/components/shared/modals/archive-tasks-modal";
import CreateTaskModal from "@/components/shared/modals/create-task-modal";
import TaskRow from "./task-row";
import { useNativeTaskListActions } from "../../hooks/use-native-task-list-actions";
import { useWorkspacePermission } from "../../hooks/use-workspace-permission";
import { nativeTaskArchive, nativeTaskReorder } from "../../lib/native-task-reorder";
import { isNativeTaskBoard } from "../../../adapters/tasker-read-model";

type ListViewProps = {
  project: ProjectWithTasks;
  disableDragDrop?: boolean;
  selectedTaskId?: string;
};

const INITIAL_VISIBLE_TASK_ROWS = 24;
const TASK_ROW_RENDER_BATCH = 48;

type ColumnSectionProps = {
  column: ProjectWithTasks["columns"][number];
  expanded: boolean;
  onAddTask: (columnId: string) => void;
  onArchive: (column: ProjectWithTasks["columns"][number]) => void;
  onToggle: (columnId: string) => void;
  projectSlug: string;
  selectedTaskId?: string;
  showDropIndicator: boolean;
  visibleTaskCount: number;
};

const ColumnSection = memo(function ColumnSection({
  column,
  expanded,
  onAddTask,
  onArchive,
  onToggle,
  projectSlug,
  selectedTaskId,
  showDropIndicator,
  visibleTaskCount,
}: ColumnSectionProps) {
  const { t } = useTranslation();
  const { canManageTasks, canCreateTasks } = useWorkspacePermission();
  const { setNodeRef } = useDroppable({
    id: column.id,
    data: {
      type: "column",
      column,
    },
  });
  const topLevelTasks = useMemo(
    () => column.tasks.filter((task) => !task.parentTaskId),
    [column.tasks],
  );
  const visibleTasks = topLevelTasks.slice(0, visibleTaskCount);

  return (
    <div
      className={cn(
        "border-b border-border/50 transition-all duration-200 overflow-auto",
        showDropIndicator && "border-l-4 border-l-ring bg-accent/35",
      )}
    >
      <div className="flex items-center justify-between py-2 px-4 bg-muted/60 border-b border-border/50">
        <button
          type="button"
          onClick={() => onToggle(column.id)}
          className="flex items-center gap-2 text-sm font-medium text-foreground hover:text-foreground transition-colors"
        >
          <ChevronRight
            className={cn(
              "w-3 h-3 transition-transform",
              expanded && "rotate-90",
            )}
          />
          <div className="flex items-center gap-2 h-4">
            {getColumnIcon(column.id, column.isFinal, column.icon)}
            <div className="flex items-center gap-1">
              <span className="mt-1 mr-1">{column.name}</span>
              <span className="text-xs text-muted-foreground mt-0.5">
                {topLevelTasks.length}
              </span>
            </div>
          </div>
        </button>

        <div className="flex items-center gap-1">
          {canCreateTasks() && <button
            type="button"
            onClick={() => onAddTask(column.id)}
            className="p-1 hover:bg-accent rounded text-muted-foreground hover:text-foreground transition-colors"
            title={t("tasks:listView.addTask")}
          >
            <SquarePlus className="w-3 h-3" strokeWidth={1.5} />
          </button>}

          {canManageTasks() && column.isFinal && column.tasks.length > 0 && (
            <button
              type="button"
              onClick={() => onArchive(column)}
              className="p-1 hover:bg-accent rounded text-muted-foreground hover:text-foreground transition-colors"
              title={t("tasks:listView.archiveAllTooltip")}
            >
              <Archive className="w-3 h-3" />
            </button>
          )}
        </div>
      </div>

      {expanded && (
        <div ref={setNodeRef} className="bg-card">
          <SortableContext
            items={visibleTasks}
            strategy={verticalListSortingStrategy}
          >
            {visibleTasks.map((task) => (
              <TaskRow
                key={task.id}
                task={task}
                projectSlug={projectSlug}
                selected={task.id === selectedTaskId}
              />
            ))}
          </SortableContext>

          {topLevelTasks.length === 0 && (
            <div className="py-6 px-4 text-center text-xs text-muted-foreground">
              {t("tasks:listView.noTasks")}
            </div>
          )}
        </div>
      )}
    </div>
  );
});

function ListView({
  project,
  disableDragDrop: disabled = false,
  selectedTaskId,
}: ListViewProps) {
  const { t } = useTranslation();
  const { setProject } = useProjectStore();
  const actions = useNativeTaskListActions();
  const { canManageTasks } = useWorkspacePermission();
  const disableDragDrop = disabled || actions.blocked || !canManageTasks();
  const {
    setAvailableTasks,
    focusNext,
    focusPrevious,
    focusedTaskId,
    clearFocus,
  } = useBulkSelectionStore();
  const { mutate: updateTask } = useUpdateTask();
  const navigate = useNavigate();
  const [activeId, setActiveId] = useState<UniqueIdentifier | null>(null);
  const [overColumnId, setOverColumnId] = useState<string | null>(null);
  const [expandedSections, setExpandedSections] = useState<
    Record<string, boolean>
  >(() => {
    const sections: Record<string, boolean> = {};
    if (project?.columns) {
      for (const col of project.columns) {
        sections[col.id] = true;
      }
    }
    return sections;
  });
  const [isTaskModalOpen, setIsTaskModalOpen] = useState(false);
  const [activeColumn, setActiveColumn] = useState<string | null>(null);
  const [isArchiveModalOpen, setIsArchiveModalOpen] = useState(false);
  const [columnToArchive, setColumnToArchive] = useState<
    ProjectWithTasks["columns"][number] | null
  >(null);
  const topLevelTaskCounts = useMemo(
    () =>
      project.columns.map(
        (column) => column.tasks.filter((task) => !task.parentTaskId).length,
      ),
    [project.columns],
  );
  const totalTopLevelTaskCount = topLevelTaskCounts.reduce(
    (total, count) => total + count,
    0,
  );
  const [visibleTaskLimit, setVisibleTaskLimit] = useState(() =>
    Math.min(INITIAL_VISIBLE_TASK_ROWS, totalTopLevelTaskCount),
  );
  const columnRenderPlan = useMemo(() => {
    let taskOffset = 0;
    return project.columns.map((column, index) => {
      const taskCount = topLevelTaskCounts[index] ?? 0;
      const visibleTaskCount = Math.max(
        0,
        Math.min(taskCount, visibleTaskLimit - taskOffset),
      );
      taskOffset += taskCount;
      return { column, visibleTaskCount };
    });
  }, [project.columns, topLevelTaskCounts, visibleTaskLimit]);

  useEffect(() => {
    setVisibleTaskLimit(
      Math.min(INITIAL_VISIBLE_TASK_ROWS, totalTopLevelTaskCount),
    );
  }, [project.id, totalTopLevelTaskCount]);

  useEffect(() => {
    if (visibleTaskLimit >= totalTopLevelTaskCount) return;

    const frame = window.requestAnimationFrame(() => {
      setVisibleTaskLimit((current) =>
        Math.min(current + TASK_ROW_RENDER_BATCH, totalTopLevelTaskCount),
      );
    });

    return () => window.cancelAnimationFrame(frame);
  }, [totalTopLevelTaskCount, visibleTaskLimit]);

  useEffect(() => {
    if (project?.columns) {
      const visibleTaskIds = project.columns
        .filter((column) => expandedSections[column.id])
        .flatMap((column) =>
          column.tasks
            .filter((task) => !task.parentTaskId)
            .map((task) => task.id),
        );
      setAvailableTasks(visibleTaskIds);
    }
  }, [project, expandedSections, setAvailableTasks]);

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
        if (focusedTaskId && project) {
          navigate({
            to: "/dashboard/workspace/$workspaceId/project/$projectId/task/$taskId",
            params: {
              workspaceId: project.workspaceId,
              projectId: project.id,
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
        delay: disableDragDrop ? 999999 : 200,
        tolerance: 8,
      },
    }),
    useSensor(KeyboardSensor),
  );

  const handleDragStart = (event: DragStartEvent) => {
    setActiveId(event.active.id);
  };

  const handleDragOver = (event: DragOverEvent) => {
    const { over } = event;
    if (!over || !activeId) {
      setOverColumnId(null);
      return;
    }

    if (project?.columns?.some((col) => col.id === over.id)) {
      setOverColumnId(over.id.toString());
      return;
    }

    const taskId = over.id.toString();
    const columnWithTask = project?.columns?.find((col) =>
      col.tasks.some((task) => task.id === taskId),
    );

    if (columnWithTask) {
      setOverColumnId(columnWithTask.id);
    } else {
      setOverColumnId(null);
    }
  };

  const handleDragEnd = (event: DragEndEvent) => {
    const { active, over } = event;
    setActiveId(null);
    setOverColumnId(null);

    if (disableDragDrop || !over || !project?.columns) return;

    const activeTaskId = active.id.toString();
    const overId = over.id.toString();
    if (actions.native || isNativeTaskBoard(project)) {
      void actions.run((board) => nativeTaskReorder(board, "columns", activeTaskId, overId));
      return;
    }
    const sourceColumn = project.columns.find((column) =>
      column.tasks.some((task) => task.id === activeTaskId),
    );
    const destinationColumn = project.columns.find(
      (column) =>
        column.id === overId || column.tasks.some((task) => task.id === overId),
    );
    const finalStatuses = new Set([
      ...project.columns
        .filter((column) => column.isFinal)
        .map((column) => column.id),
      "archived",
    ]);
    const allTasks = [
      ...project.columns.flatMap((column) => column.tasks),
      ...project.plannedTasks,
      ...project.archivedTasks,
    ];
    const hasIncompleteSubtasks = allTasks.some(
      (task) =>
        task.parentTaskId === activeTaskId && !finalStatuses.has(task.status),
    );

    if (
      sourceColumn &&
      destinationColumn &&
      sourceColumn.id !== destinationColumn.id &&
      hasIncompleteSubtasks
    ) {
      toast.error("Complete all subtasks before moving this task.");
      return;
    }

    const updatedProject = produce(project, (draft) => {
      const sourceColumn = draft?.columns?.find((col) =>
        col.tasks.some((task) => task.id === activeTaskId),
      );
      const destinationColumn = draft?.columns?.find(
        (col) =>
          col.id === overId || col.tasks.some((task) => task.id === overId),
      );

      if (!sourceColumn || !destinationColumn) return;

      const sourceTaskIndex = sourceColumn.tasks.findIndex(
        (task) => task.id === activeTaskId,
      );
      const task = sourceColumn.tasks[sourceTaskIndex];

      sourceColumn.tasks = sourceColumn.tasks.filter(
        (t) => t.id !== activeTaskId,
      );

      if (sourceColumn.id === destinationColumn.id) {
        let destinationIndex = destinationColumn.tasks.findIndex(
          (t) => t.id === overId,
        );
        if (sourceTaskIndex <= destinationIndex) {
          destinationIndex += 1;
        }
        destinationColumn.tasks.splice(destinationIndex, 0, task);

        destinationColumn.tasks.forEach((t, index) => {
          updateTask({
            ...t,
            status: destinationColumn.id,
            position: index,
          });
        });
      } else {
        task.status = destinationColumn.id;
        const destinationIndex =
          overId === destinationColumn.id
            ? destinationColumn.tasks.length
            : destinationColumn.tasks.findIndex((t) => t.id === overId) + 1;

        destinationColumn.tasks.splice(destinationIndex, 0, task);

        destinationColumn.tasks.forEach((t, index) => {
          updateTask({
            ...t,
            status: destinationColumn.id,
            position: index,
          });
        });

        sourceColumn.tasks.forEach((t, index) => {
          updateTask({
            ...t,
            position: index,
          });
        });
      }
    });

    setProject(updatedProject);
  };

  const toggleSection = useCallback((sectionId: string) => {
    setExpandedSections((prev) => ({
      ...prev,
      [sectionId]: !prev[sectionId],
    }));
  }, []);

  const handleAddTask = useCallback((columnId: string) => {
    setIsTaskModalOpen(true);
    setActiveColumn(actions.native ? project.columns.find((column) => column.id === columnId)?.slug : columnId);
  }, [actions.native, project.columns]);

  const handleArchiveClick = useCallback(
    (column: ProjectWithTasks["columns"][number]) => {
      if (!column.isFinal || column.tasks.length === 0) return;
      setColumnToArchive(column);
      setIsArchiveModalOpen(true);
    },
    [],
  );

  const handleConfirmArchive = () => {
    if (!columnToArchive || !canManageTasks()) return;
    if (actions.native || isNativeTaskBoard(project)) {
      const ids = columnToArchive.tasks.map((task) => task.id);
      void actions.run((board) => nativeTaskArchive(board, columnToArchive.id, ids),
        (count) => toast.success(t("tasks:archive.success", { count })));
      setIsArchiveModalOpen(false);
      setColumnToArchive(null);
      return;
    }

    const updatedProject = produce(project, (draft) => {
      const archivedColumn = draft?.columns?.find(
        (col) => col.id === columnToArchive.id,
      );
      if (!archivedColumn) return;

      for (const task of archivedColumn.tasks) {
        updateTask({
          ...task,
          status: "archived",
        });
      }

      archivedColumn.tasks = [];
    });

    setProject(updatedProject);
    toast.success(
      t("tasks:archive.success", { count: columnToArchive.tasks.length }),
    );

    setIsArchiveModalOpen(false);
    setColumnToArchive(null);
  };

  if (!project?.columns) {
    return null;
  }

  const activeTask = activeId
    ? project.columns
        ?.flatMap((col) => col.tasks)
        .find((task) => task.id === activeId)
    : null;

  return (
    <DndContext
      sensors={sensors}
      collisionDetection={closestCorners}
      onDragStart={handleDragStart}
      onDragOver={handleDragOver}
      onDragEnd={handleDragEnd}
      modifiers={[snapCenterToCursor]}
    >
      <div className="w-full h-full overflow-auto bg-muted/20">
        <div className="divide-y divide-border/50">
          {columnRenderPlan.map(({ column, visibleTaskCount }) => (
            <ColumnSection
              key={column.id}
              column={column}
              expanded={Boolean(expandedSections[column.id])}
              onAddTask={handleAddTask}
              onArchive={handleArchiveClick}
              onToggle={toggleSection}
              projectSlug={project.slug ?? ""}
              selectedTaskId={selectedTaskId}
              showDropIndicator={Boolean(
                activeId && overColumnId === column.id,
              )}
              visibleTaskCount={visibleTaskCount}
            />
          ))}
        </div>
      </div>

      <DragOverlay>
        {activeTask && (
          <div className="bg-card border border-border rounded-lg shadow-lg p-2 max-w-[200px] cursor-grabbing">
            <div className="flex items-center gap-2">
              <div className="flex-shrink-0">
                <Flag
                  className={cn(
                    "w-3 h-3",
                    priorityColorsTaskCard[
                      activeTask.priority as keyof typeof priorityColorsTaskCard
                    ],
                  )}
                />
              </div>

              <div className="flex-1 min-w-0">
                <div className="flex items-center gap-1.5">
                  <span className="text-xs text-foreground truncate">
                    {activeTask.title}
                  </span>
                  {activeTask.number != null ? (
                    <span className="text-[10px] font-mono text-muted-foreground">
                      #{activeTask.number}
                    </span>
                  ) : null}
                </div>
              </div>
            </div>
          </div>
        )}
      </DragOverlay>

      <CreateTaskModal
        open={isTaskModalOpen}
        projectId={project.id}
        onClose={() => setIsTaskModalOpen(false)}
        status={activeColumn ?? "done"}
      />
      <ArchiveTasksModal
        open={isArchiveModalOpen}
        onClose={() => {
          setIsArchiveModalOpen(false);
          setColumnToArchive(null);
        }}
        onConfirm={handleConfirmArchive}
        taskCount={columnToArchive?.tasks.length ?? 0}
      />

      <BulkToolbar />
    </DndContext>
  );
}

export default ListView;
