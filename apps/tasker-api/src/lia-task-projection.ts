/** Shared closed task projection primitives; internal native API boundary only. */
import { z } from "zod";

import type { TaskView } from "./task/routes.js";

export type TaskJson =
  | null
  | boolean
  | number
  | string
  | readonly TaskJson[]
  | { readonly [key: string]: TaskJson };

export class LiaTaskProjectionError extends Error {
  constructor() {
    super("Invalid task projection");
    this.name = "LiaTaskProjectionError";
  }
}

export const text = z
  .string()
  .refine(
    (value) =>
      !value.includes("\0") &&
      Buffer.from(value, "utf8").toString("utf8") === value,
  );
export const uuid = z
  .string()
  .regex(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
export const publicId = text.refine(
  (value) => [...value].length >= 1 && [...value].length <= 80,
);
export const timestamp = z
  .string()
  .regex(/^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$/)
  .refine(
    (value) =>
      !value.startsWith("0000") &&
      Number.isFinite(Date.parse(value)) &&
      new Date(value).toISOString() === value,
  );
export const date = z
  .string()
  .regex(/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/)
  .refine((value) => timestamp.safeParse(value + "T00:00:00.000Z").success);

/** Reject values JSON serialization would silently omit, coerce or execute. */
export function jsonValue(
  value: unknown,
  ancestors = new Set<object>(),
): value is TaskJson {
  if (value === null || typeof value === "boolean") return true;
  if (typeof value === "string") return text.safeParse(value).success;
  if (typeof value === "number") return Number.isFinite(value);
  if (typeof value !== "object" || ancestors.has(value)) return false;
  if (
    !Array.isArray(value) &&
    ![Object.prototype, null].includes(Object.getPrototypeOf(value))
  )
    return false;
  ancestors.add(value);
  try {
    const keys = Reflect.ownKeys(value);
    if (Array.isArray(value) && keys.length !== value.length + 1) return false;
    for (const key of keys) {
      if (Array.isArray(value) && key === "length") continue;
      if (typeof key !== "string" || !text.safeParse(key).success) return false;
      if (
        Array.isArray(value) &&
        (!/^(0|[1-9][0-9]*)$/.test(key) || Number(key) >= value.length)
      )
        return false;
      const descriptor = Object.getOwnPropertyDescriptor(value, key)!;
      if (
        !descriptor.enumerable ||
        !("value" in descriptor) ||
        !jsonValue(descriptor.value, ancestors)
      )
        return false;
    }
    return true;
  } finally {
    ancestors.delete(value);
  }
}

export const metadata = z.custom<Record<string, TaskJson>>(
  (value) =>
    value !== null &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    jsonValue(value),
);
export const summaryObject = z
  .object({
    id: uuid,
    project_id: publicId,
    title: text,
    number: z.number().int().nullable(),
    position: z.number().int().nullable(),
    status: text,
    priority: text.nullable(),
    description: text.nullable(),
    description_included: z.boolean(),
    start_date: date.nullable(),
    due_date: date.nullable(),
    created_at: timestamp,
    assignee_id: uuid.nullable(),
    assignee_name: text.nullable(),
    assignee_image: text.nullable(),
    parent_task_id: uuid.nullable(),
    subtask_depth: z.number().int().min(0),
    labels: z.array(z.object({ id: uuid, name: text, color: text }).strict()),
    external_links: z.array(
      z
        .object({
          id: uuid,
          task_id: uuid,
          integration_id: text.nullable(),
          resource_type: text,
          external_id: text,
          url: text,
          title: text.nullable(),
          metadata: metadata.nullable(),
        })
        .strict(),
    ),
  })
  .strict();

export const summarySchema = summaryObject.refine(
  (value) => value.description_included || value.description === null,
);

type ParsedDetail = z.infer<typeof summarySchema>;
type ParsedLink = ParsedDetail["external_links"][number];
export type LiaTaskSummary = Readonly<
  Omit<ParsedDetail, "labels" | "external_links">
> & {
  readonly labels: readonly Readonly<ParsedDetail["labels"][number]>[];
  readonly external_links: readonly (Readonly<Omit<ParsedLink, "metadata">> & {
    readonly metadata: Readonly<Record<string, TaskJson>> | null;
  })[];
};

export function freeze<T>(value: T): T {
  if (value !== null && typeof value === "object") {
    for (const child of Object.values(value)) freeze(child);
    Object.freeze(value);
  }
  return value;
}

export function validateProjection<T>(schema: z.ZodType<T>, value: unknown): T {
  try {
    if (!jsonValue(value)) throw new LiaTaskProjectionError();
    return freeze(structuredClone(schema.parse(value)));
  } catch {
    throw new LiaTaskProjectionError();
  }
}

export function assertSummaryScope(
  result: LiaTaskSummary,
  scope: { taskId?: string; projectPublicId: string },
): void {
  if (
    (scope.taskId !== undefined && result.id !== uuid.parse(scope.taskId)) ||
    result.project_id !== publicId.parse(scope.projectPublicId) ||
    result.external_links.some((link) => link.task_id !== result.id)
  )
    throw new LiaTaskProjectionError();
}

export function summaryFields(view: TaskView, descriptionIncluded: boolean) {
  for (const key of ["parentTaskId", "subtaskDepth"]) {
    if (!Object.hasOwn(view, key)) throw new LiaTaskProjectionError();
  }
  const civil = (value: string | null) =>
    value === null ? null : timestamp.parse(value).slice(0, 10);
  return {
    id: view.id,
    project_id: view.projectId,
    title: view.title,
    number: view.number,
    position: view.position,
    status: view.status,
    priority: view.priority,
    description: descriptionIncluded ? view.description : null,
    description_included: descriptionIncluded,
    start_date: civil(view.startDate),
    due_date: civil(view.dueDate),
    created_at: timestamp.parse(view.createdAt),
    assignee_id: view.assigneeId,
    assignee_name: view.assigneeName,
    assignee_image: view.assigneeImage,
    parent_task_id: view.parentTaskId,
    subtask_depth: view.subtaskDepth,
    labels: view.labels,
    external_links: view.externalLinks.map((link) => ({
      id: link.id,
      task_id: link.taskId,
      integration_id: link.integrationId,
      resource_type: link.resourceType,
      external_id: link.externalId,
      url: link.url,
      title: link.title,
      metadata: link.metadata,
    })),
  };
}

export function projectLiaTaskSummary(
  view: TaskView,
  scope: { taskId?: string; projectPublicId: string },
  descriptionIncluded: boolean,
): LiaTaskSummary {
  const result = validateProjection(
    summarySchema,
    summaryFields(view, descriptionIncluded),
  );
  assertSummaryScope(result, scope);
  return result;
}
