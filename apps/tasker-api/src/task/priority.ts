import { HTTPException } from "hono/http-exception";

export const TASK_PRIORITIES = [
  "no-priority",
  "low",
  "medium",
  "high",
  "urgent",
] as const;

export type TaskPriority = (typeof TASK_PRIORITIES)[number];

const taskPriorities = new Set<string>(TASK_PRIORITIES);

export const isTaskPriority = (value: unknown): value is TaskPriority =>
  typeof value === "string" && taskPriorities.has(value);

export const assertTaskPriority = (value: unknown): TaskPriority => {
  if (!isTaskPriority(value)) {
    throw new HTTPException(400, {
      message: `Invalid task priority: ${String(value)}`,
    });
  }
  return value;
};
