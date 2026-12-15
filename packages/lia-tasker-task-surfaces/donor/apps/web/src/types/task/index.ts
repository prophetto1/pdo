// @ts-nocheck
type TaskLabel = {
  id: string;
  name: string;
  color: string;
};

type TaskExternalLink = {
  id: string;
  taskId: string;
  integrationId: string;
  resourceType: string;
  externalId: string;
  url: string;
  title: string | null;
  metadata: Record<string, unknown> | null;
};

type Task = {
  id: string;
  title: string;
  number: number | null;
  description: string | null;
  status: string;
  priority: string | null;
  startDate: string | null;
  dueDate: string | null;
  position: number | null;
  createdAt: string;
  updatedAt?: string;
  userId: string | null;
  assigneeId: string | null;
  assigneeName: string | null;
  assigneeImage?: string | null;
  projectId: string;
  columnId?: string | null;
  /** Parent task id when this task is a `subtask` relation target. */
  parentTaskId?: string | null;
  /** Nesting depth from subtask relations (0 = top-level). */
  subtaskDepth?: number;
  /** Number of descendants that participate in an atomic subtree move. */
  descendantCount?: number;
  labels?: TaskLabel[];
  externalLinks?: TaskExternalLink[];
};

export default Task;
