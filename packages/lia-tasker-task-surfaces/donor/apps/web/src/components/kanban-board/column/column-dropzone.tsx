// @ts-nocheck
import { useDroppable } from "@dnd-kit/core";
import {
  SortableContext,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { useEffect } from "react";
import type { ProjectWithTasks } from "@/types/project";
import TaskCard from "../task-card";

type ColumnDropzoneProps = {
  column: ProjectWithTasks["columns"][number];
  disableDragDrop?: boolean;
  onIsOverChange?: (isOver: boolean) => void;
};

export function ColumnDropzone({
  column,
  disableDragDrop = false,
  onIsOverChange,
}: ColumnDropzoneProps) {
  const { setNodeRef, isOver } = useDroppable({
    id: column.id,
    data: {
      type: "column",
      column,
    },
  });

  useEffect(() => {
    onIsOverChange?.(isOver);
  }, [isOver, onIsOverChange]);

  return (
    <div
      ref={setNodeRef}
      className="flex min-h-0 flex-1 flex-col"
      data-tasker-column-dropzone={column.id}
    >
      <SortableContext
        items={column.tasks.map((task) => task.id)}
        strategy={verticalListSortingStrategy}
      >
        <div className="flex min-h-12 flex-1 flex-col gap-2 pb-3">
          {column.tasks.map((task) => (
            <TaskCard
              key={task.id}
              task={task}
              disableDragDrop={disableDragDrop}
            />
          ))}
          {/* Hit target for empty / lower half of column */}
          {column.tasks.length === 0 ? (
            <div className="min-h-16 flex-1 rounded-md border border-dashed border-border/50" />
          ) : null}
        </div>
      </SortableContext>
    </div>
  );
}
