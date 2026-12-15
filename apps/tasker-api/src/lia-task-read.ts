/** Strict native board/activity projection; transport and authorization live outside. */
import { z } from "zod";
import type { NativeTaskBoardView } from "./task/service.js";
import type { NativeTaskActivityView } from "./activity/service.js";
import {
  LiaTaskProjectionError,
  metadata,
  projectLiaTaskSummary,
  publicId,
  summarySchema,
  text,
  timestamp,
  uuid,
  validateProjection,
} from "./lia-task-projection.js";

const pagination = z
  .object({
    total: z.number().int().min(0).safe(),
    page: z.number().int().min(1).safe(),
    page_size: z.number().int().min(1).max(100),
    total_pages: z.number().int().min(1).safe(),
  })
  .strict()
  .refine(
    (v) => v.total_pages === Math.max(1, Math.ceil(v.total / v.page_size)),
  );
const column = z
  .object({
    id: text,
    slug: text,
    name: text,
    icon: text.nullable(),
    is_final: z.boolean(),
    tasks: z.array(summarySchema),
  })
  .strict()
  .refine((v) => v.id === v.slug);
const boardSchema = z
  .object({
    data: z
      .object({
        id: publicId,
        organization_public_id: publicId,
        name: text,
        description: text.nullable(),
        task_key: text,
        columns: z.array(column),
        archived_tasks: z.array(summarySchema),
        planned_tasks: z.array(summarySchema),
        unmapped_tasks: z.array(summarySchema),
      })
      .strict(),
    pagination,
  })
  .strict();
const activity = z
  .object({
    id: uuid,
    task_id: uuid,
    type: text,
    actor_user_id: uuid.nullable(),
    content: text.nullable(),
    event_data: metadata.nullable(),
    external_user_name: text.nullable(),
    external_user_avatar: text.nullable(),
    external_source: text.nullable(),
    external_url: text.nullable(),
    created_at: timestamp,
  })
  .strict();
const activitySchema = z
  .object({ items: z.array(activity), pagination })
  .strict();

export type LiaTaskBoard = Readonly<z.infer<typeof boardSchema>>;
export type LiaTaskActivityPage = Readonly<z.infer<typeof activitySchema>>;

function page(view: NativeTaskActivityView["pagination"]) {
  return {
    total: view.total,
    page: view.page,
    page_size: view.pageSize,
    total_pages: view.totalPages,
  };
}

export function projectLiaTaskBoard(
  view: NativeTaskBoardView,
  scope: { projectPublicId: string; organizationPublicId: string },
  descriptionIncluded: boolean,
): LiaTaskBoard {
  try {
    const summary = (
      task: NativeTaskBoardView["data"]["unmappedTasks"][number],
    ) => projectLiaTaskSummary(task, scope, descriptionIncluded);
    const result = validateProjection(boardSchema, {
      data: {
        id: view.data.id,
        organization_public_id: view.data.workspaceId,
        name: view.data.name,
        description: view.data.description,
        task_key: view.data.slug,
        columns: view.data.columns.map((c) => ({
          id: c.id,
          slug: c.slug,
          name: c.name,
          icon: c.icon,
          is_final: c.isFinal,
          tasks: c.tasks.map(summary),
        })),
        archived_tasks: view.data.archivedTasks.map(summary),
        planned_tasks: view.data.plannedTasks.map(summary),
        unmapped_tasks: view.data.unmappedTasks.map(summary),
      },
      pagination: page(view.pagination),
    });
    if (
      result.data.id !== publicId.parse(scope.projectPublicId) ||
      result.data.organization_public_id !==
        publicId.parse(scope.organizationPublicId)
    )
      throw new LiaTaskProjectionError();
    const columns = new Set(result.data.columns.map((c) => c.slug));
    const tasks = [
      ...result.data.columns.flatMap((c) => c.tasks),
      ...result.data.archived_tasks,
      ...result.data.planned_tasks,
      ...result.data.unmapped_tasks,
    ];
    if (
      columns.size !== result.data.columns.length ||
      new Set(tasks.map((t) => t.id)).size !== tasks.length ||
      tasks.length > result.pagination.page_size ||
      result.data.columns.some((c) =>
        c.tasks.some(
          (t) =>
            t.status !== c.slug ||
            t.status === "planned" ||
            t.status === "archived",
        ),
      ) ||
      result.data.planned_tasks.some((t) => t.status !== "planned") ||
      result.data.archived_tasks.some((t) => t.status !== "archived") ||
      result.data.unmapped_tasks.some(
        (t) =>
          columns.has(t.status) ||
          t.status === "planned" ||
          t.status === "archived",
      )
    )
      throw new LiaTaskProjectionError();
    return result;
  } catch {
    throw new LiaTaskProjectionError();
  }
}

export function projectLiaTaskActivity(
  view: NativeTaskActivityView,
  scope: { taskId: string },
): LiaTaskActivityPage {
  try {
    const result = validateProjection(activitySchema, {
      items: view.items.map((item) => ({
        id: item.id,
        task_id: item.taskId,
        type: item.type,
        actor_user_id: item.userId,
        content: item.content,
        event_data: item.eventData,
        external_user_name: item.externalUserName,
        external_user_avatar: item.externalUserAvatar,
        external_source: item.externalSource,
        external_url: item.externalUrl,
        created_at: item.createdAt,
      })),
      pagination: page(view.pagination),
    });
    if (
      result.items.some((item) => item.task_id !== uuid.parse(scope.taskId)) ||
      new Set(result.items.map((item) => item.id)).size !==
        result.items.length ||
      result.items.length > result.pagination.page_size
    )
      throw new LiaTaskProjectionError();
    return result;
  } catch {
    throw new LiaTaskProjectionError();
  }
}
