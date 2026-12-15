// @ts-nocheck
import { client } from "@kaneo/libs";
import type { InferRequestType } from "hono/client";
import { toCalendarDayString } from "@/lib/gantt-dates";

export type CreateTaskRequest = InferRequestType<
  (typeof client)["task"][":projectId"]["$post"]
>["json"] &
  InferRequestType<(typeof client)["task"][":projectId"]["$post"]>["param"];

async function createTask(
  title: string,
  description: string,
  projectId: string,
  userId: string,
  status: string,
  startDate: Date | undefined,
  dueDate: Date | undefined,
  priority: string,
) {
  if (!projectId) {
    throw new Error("No project selected for task creation");
  }

  const response = await client.task[":projectId"].$post({
    json: {
      title,
      description,
      userId,
      status,
      // Calendar day only — toISOString() shifts the day west of UTC (#374).
      startDate: startDate ? toCalendarDayString(startDate) : undefined,
      dueDate: dueDate ? toCalendarDayString(dueDate) : undefined,
      priority,
    },
    param: { projectId },
  });

  if (!response.ok) {
    const error = await response.text();
    throw new Error(error);
  }

  const data = await response.json();

  return data;
}

export default createTask;
