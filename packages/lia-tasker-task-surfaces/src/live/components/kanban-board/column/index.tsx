// @ts-nocheck
import { useState } from "react";
import type { TaskerReadProject as ProjectWithTasks } from "../../../../adapters/tasker-read-model";
import { ColumnDropzone } from "@/components/kanban-board/column/column-dropzone";
import { ColumnHeader } from "@/components/kanban-board/column/column-header";

type ColumnProps = {
  column: ProjectWithTasks["columns"][number];
  disableDragDrop?: boolean;
};

function Column({ column, disableDragDrop = false }: ColumnProps) {
  const [isDropzoneOver, setIsDropzoneOver] = useState(false);

  return (
    <div
      data-tasker-board-column=""
      data-tasker-board-column-drop={isDropzoneOver ? "true" : "false"}
      className={`group relative flex h-full min-h-0 w-full flex-col overflow-hidden rounded-xl border transition-all duration-300 ease-out ${
        isDropzoneOver
          ? "border-ring/40 bg-accent/60 shadow-md ring-2 ring-ring/30"
          : "border-border/70 bg-muted shadow-xs/5 hover:border-border dark:bg-muted/80"
      }`}
    >
      <div className="shrink-0 rounded-t-xl border-b border-border/60 bg-muted/50 px-3 py-2 dark:bg-background/20">
        <ColumnHeader column={column} />
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden px-2 py-1 [-webkit-overflow-scrolling:touch]">
        <ColumnDropzone
          column={column}
          disableDragDrop={disableDragDrop}
          onIsOverChange={setIsDropzoneOver}
        />
      </div>
    </div>
  );
}

export default Column;
