export type SubtaskRelation = {
  sourceTaskId: string;
  targetTaskId: string;
};

export type TaskHierarchy = {
  parentTaskId: string | null;
  subtaskDepth: number;
};

const MAX_DERIVED_DEPTH = 32;

/**
 * Derive display-only hierarchy metadata from relations ordered oldest-first.
 * The first parent wins if malformed legacy data assigns more than one parent.
 * Cycles are bounded by counting unique parent hops, so list reads always finish.
 */
export const deriveTaskHierarchy = (
  relations: readonly SubtaskRelation[],
): Map<string, TaskHierarchy> => {
  const parentByTask = new Map<string, string>();
  const relatedTaskIds = new Set<string>();

  for (const relation of relations) {
    const { sourceTaskId, targetTaskId } = relation;
    relatedTaskIds.add(sourceTaskId);
    relatedTaskIds.add(targetTaskId);
    if (
      sourceTaskId !== targetTaskId &&
      !parentByTask.has(targetTaskId)
    ) {
      parentByTask.set(targetTaskId, sourceTaskId);
    }
  }

  const hierarchy = new Map<string, TaskHierarchy>();
  for (const taskId of relatedTaskIds) {
    const parentTaskId = parentByTask.get(taskId) ?? null;
    if (!parentTaskId) {
      hierarchy.set(taskId, { parentTaskId: null, subtaskDepth: 0 });
      continue;
    }

    const visited = new Set<string>([taskId]);
    let currentTaskId = taskId;
    let subtaskDepth = 0;
    while (subtaskDepth < MAX_DERIVED_DEPTH) {
      const parentId = parentByTask.get(currentTaskId);
      if (!parentId) break;
      subtaskDepth += 1;
      if (visited.has(parentId)) break;
      visited.add(parentId);
      currentTaskId = parentId;
    }

    hierarchy.set(taskId, { parentTaskId, subtaskDepth });
  }

  return hierarchy;
};

export const countTaskDescendants = (
  taskId: string,
  relations: readonly SubtaskRelation[],
): number => {
  const children = new Map<string, string[]>();
  for (const relation of relations) {
    const bucket = children.get(relation.sourceTaskId) ?? [];
    bucket.push(relation.targetTaskId);
    children.set(relation.sourceTaskId, bucket);
  }
  const visited = new Set<string>([taskId]);
  const queue = [...(children.get(taskId) ?? [])];
  while (queue.length > 0) {
    const candidate = queue.shift();
    if (!candidate || visited.has(candidate)) continue;
    visited.add(candidate);
    queue.push(...(children.get(candidate) ?? []));
  }
  return Math.max(0, visited.size - 1);
};
