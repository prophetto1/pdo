const SUBTASK_INDENT_PX = 44;
const MAX_VISUAL_SUBTASK_DEPTH = 3;

export type TaskRowHierarchy = {
  depth: number;
  visualDepth: number;
  isSubtask: boolean;
  indentPx: number;
};

export const getTaskRowHierarchy = (
  subtaskDepth: number | null | undefined,
): TaskRowHierarchy => {
  const depth =
    typeof subtaskDepth === "number" && Number.isFinite(subtaskDepth)
      ? Math.max(0, Math.floor(subtaskDepth))
      : 0;
  const visualDepth = Math.min(depth, MAX_VISUAL_SUBTASK_DEPTH);

  return {
    depth,
    visualDepth,
    isSubtask: depth > 0,
    indentPx: visualDepth * SUBTASK_INDENT_PX,
  };
};
