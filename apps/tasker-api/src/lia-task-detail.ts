/** Closed task detail projection, shared by native responses and durable receipts. */
import { z } from "zod";
import type { TaskView } from "./task/routes.js";
import {
  assertSummaryScope,
  summaryFields,
  summaryObject,
  validateProjection,
  type LiaTaskSummary,
} from "./lia-task-projection.js";
export type { TaskJson } from "./lia-task-projection.js";

export class LiaTaskDetailError extends Error {
  constructor() {
    super("Invalid task detail projection");
    this.name = "LiaTaskDetailError";
  }
}

const { labels, external_links, ...summaryFieldsSchema } = summaryObject.shape;
// Keep the existing detail serialization order used in durable receipts.
const detailSchema = z
  .object({
    ...summaryFieldsSchema,
    description_included: z.literal(true),
    descendant_count: z.number().int().min(0),
    labels,
    external_links,
  })
  .strict();
export type LiaTaskDetail = LiaTaskSummary &
  Readonly<{
    description_included: true;
    descendant_count: number;
  }>;

export function validateLiaTaskDetail(
  value: unknown,
  scope: { taskId: string; projectPublicId: string },
): LiaTaskDetail {
  try {
    const result = validateProjection(detailSchema, value);
    assertSummaryScope(result, scope);
    return result;
  } catch {
    throw new LiaTaskDetailError();
  }
}

export function projectLiaTaskDetail(
  view: TaskView,
  scope: { taskId: string; projectPublicId: string },
): LiaTaskDetail {
  try {
    // Mutation views cannot invent the hierarchy count required by detail.
    if (!Object.hasOwn(view, "descendantCount")) throw new LiaTaskDetailError();
    return validateLiaTaskDetail(
      {
        ...summaryFields(view, true),
        descendant_count: view.descendantCount,
      },
      scope,
    );
  } catch {
    throw new LiaTaskDetailError();
  }
}
