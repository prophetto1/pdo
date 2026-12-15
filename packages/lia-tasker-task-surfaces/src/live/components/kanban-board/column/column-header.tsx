// @ts-nocheck
import { produce } from "immer";
import { Archive, SquarePlus } from "@tasker/icons";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import CreateTaskModal from "@/components/shared/modals/create-task-modal";
import { useUpdateTask } from "@/hooks/mutations/task/use-update-task";
import { useWorkspacePermission } from "@/hooks/use-workspace-permission";
import { getColumnIcon } from "@/lib/column";
import { toast } from "@/lib/toast";
import useProjectStore from "@/store/project";
import type { ProjectWithTasks } from "@/types/project";
import { ArchiveTasksModal } from "@/components/shared/modals/archive-tasks-modal";
import { useNativeTaskListActions } from "../../../hooks/use-native-task-list-actions";
import { nativeTaskArchive } from "../../../lib/native-task-reorder";
import { isNativeTaskBoard } from "../../../../adapters/tasker-read-model";

type ColumnHeaderProps = {
  column: ProjectWithTasks["columns"][number];
};

export function ColumnHeader({ column }: ColumnHeaderProps) {
  const { t } = useTranslation();
  const { project, setProject } = useProjectStore();
  const actions = useNativeTaskListActions();
  const { mutate: updateTask } = useUpdateTask();
  const { canManageTasks, canCreateTasks } = useWorkspacePermission();
  const canTask = canManageTasks();
  const canCreate = canCreateTasks();

  const [isArchiveModalOpen, setIsArchiveModalOpen] = useState(false);
  const [archiveIds, setArchiveIds] = useState<string[]>([]);
  const [isTaskModalOpen, setIsTaskModalOpen] = useState(false);

  const handleConfirmArchive = () => {
    if (!canTask || !column.isFinal || !project) return;
    if (actions.native || isNativeTaskBoard(project)) {
      void actions.run((board) => nativeTaskArchive(board, column.id, archiveIds),
        (count) => toast.success(t("tasks:archive.success", { count })));
      setIsArchiveModalOpen(false);
      return;
    }

    const updatedProject = produce(project, (draft) => {
      const archivedColumn = draft?.columns?.find(
        (col) => col.id === column.id,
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
    toast.success(t("tasks:archive.success", { count: column.tasks.length }));
    setIsArchiveModalOpen(false);
  };

  return (
    <div className="flex min-w-0 items-center justify-between gap-1">
      <div className="flex min-w-0 items-center gap-1.5">
        <span className="shrink-0 text-muted-foreground">
          {getColumnIcon(column.id, column.isFinal, column.icon)}
        </span>
        <span className="truncate text-xs font-medium text-foreground/95 md:text-sm">
          {column.name}
        </span>
        <span className="shrink-0 rounded-md bg-muted px-1 py-0.5 text-[10px] font-medium tabular-nums text-muted-foreground md:px-1.5 md:text-xs">
          {column.tasks.length}
        </span>
      </div>

      <div className="flex items-center">
        {canTask && column.isFinal && column.tasks.length > 0 && (
          <button
            type="button"
            disabled={actions.blocked}
            onClick={() => {
              setArchiveIds(column.tasks.map((task) => task.id));
              setIsArchiveModalOpen(true);
            }}
            className="flex items-center rounded-md px-2 py-1 text-left text-muted-foreground transition-all hover:bg-accent/50"
            title={t("tasks:listView.archiveAllTooltip")}
          >
            <Archive className="w-4 h-4 text-muted-foreground" />
          </button>
        )}
        {canCreate && (
          <button
            type="button"
            onClick={() => setIsTaskModalOpen(true)}
            className="flex items-center rounded-md px-2 py-1 text-left text-muted-foreground transition-all hover:bg-accent/50"
            title={t("tasks:kanban.addTask")}
          >
            <SquarePlus
              className="w-3 h-3 text-muted-foreground"
              strokeWidth={1.5}
            />
          </button>
        )}
      </div>

      <CreateTaskModal
        open={isTaskModalOpen}
        onClose={() => setIsTaskModalOpen(false)}
        projectId={project?.id}
        status={actions.native ? column.slug : column.id}
      />

      <ArchiveTasksModal
        open={isArchiveModalOpen}
        onClose={() => setIsArchiveModalOpen(false)}
        onConfirm={handleConfirmArchive}
        taskCount={archiveIds.length}
      />
    </div>
  );
}
