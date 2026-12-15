import { TaskApiError, type TaskApiClient } from "./task-api-client";
import {
  captureBoardQuery,
  type TaskActivity,
  type TaskBoard,
  type TaskBoardQuery,
} from "./task-api-validation";

/** A client collection is not a fabricated single wire page or a frozen snapshot. */
export type TaskBoardCollection = Readonly<{
  data: TaskBoard["data"];
  total: number;
}>;
export type TaskActivityCollection = Readonly<{
  items: TaskActivity[];
  total: number;
}>;

function current(client: TaskApiClient, signal?: AbortSignal) {
  if (!client.isCurrent() || signal?.aborted)
    throw new TaskApiError("scope_changed", "none");
}
function boardMetadata(board: TaskBoard): string {
  const d = board.data;
  return JSON.stringify([
    d.id,
    d.organization_public_id,
    d.name,
    d.description,
    d.task_key,
    d.columns.map((c) => [c.id, c.slug, c.name, c.icon, c.is_final]),
  ]);
}

export async function collectTaskBoard(
  client: TaskApiClient,
  filters: Omit<TaskBoardQuery, "page" | "limit"> = {},
  signal?: AbortSignal,
): Promise<TaskBoardCollection> {
  if (Object.hasOwn(filters, "page") || Object.hasOwn(filters, "limit"))
    throw new TaskApiError("invalid_input", "not_sent");
  let query: TaskBoardQuery;
  try {
    query = captureBoardQuery(filters);
  } catch {
    throw new TaskApiError("invalid_input", "not_sent");
  }
  for (let pass = 0; pass < 2; pass++) {
    current(client, signal);
    const first = await client.readBoard(
      { ...query, page: 1, limit: 100 },
      { signal },
    );
    current(client, signal);
    const metadata = boardMetadata(first),
      total = first.pagination.total;
    const data: TaskBoard["data"] = {
      ...first.data,
      columns: first.data.columns.map((c) => ({ ...c, tasks: [] })),
      archived_tasks: [],
      planned_tasks: [],
      unmapped_tasks: [],
    };
    const ids = new Set<string>();
    let changed = false;
    for (let page = 1; page <= first.pagination.total_pages; page++) {
      current(client, signal);
      const next =
        page === 1
          ? first
          : await client.readBoard({ ...query, page, limit: 100 }, { signal });
      current(client, signal);
      if (
        boardMetadata(next) !== metadata ||
        next.pagination.total !== total ||
        next.pagination.total_pages !== first.pagination.total_pages
      ) {
        changed = true;
        break;
      }
      const sources = [
        ...next.data.columns.map((c) => c.tasks),
        next.data.archived_tasks,
        next.data.planned_tasks,
        next.data.unmapped_tasks,
      ];
      const targets = [
        ...data.columns.map((c) => c.tasks),
        data.archived_tasks,
        data.planned_tasks,
        data.unmapped_tasks,
      ];
      sources.forEach((tasks, group) =>
        tasks.forEach((task) => {
          if (ids.has(task.id)) changed = true;
          else {
            ids.add(task.id);
            targets[group].push(task);
          }
        }),
      );
      if (changed) break;
    }
    if (!changed && ids.size === total) return { data, total };
  }
  throw new TaskApiError("collection_changed", "none");
}

export async function collectTaskActivity(
  client: TaskApiClient,
  taskId: string,
  signal?: AbortSignal,
): Promise<TaskActivityCollection> {
  for (let pass = 0; pass < 2; pass++) {
    current(client, signal);
    const first = await client.readActivity(
      taskId,
      { page: 1, limit: 100 },
      { signal },
    );
    current(client, signal);
    const items: TaskActivity[] = [],
      ids = new Set<string>(),
      total = first.pagination.total;
    let changed = false;
    for (let page = 1; page <= first.pagination.total_pages; page++) {
      current(client, signal);
      const next =
        page === 1
          ? first
          : await client.readActivity(taskId, { page, limit: 100 }, { signal });
      current(client, signal);
      if (
        next.pagination.total !== total ||
        next.pagination.total_pages !== first.pagination.total_pages
      ) {
        changed = true;
        break;
      }
      for (const activity of next.items) {
        if (ids.has(activity.id)) changed = true;
        else {
          ids.add(activity.id);
          items.push(activity);
        }
      }
      if (changed) break;
    }
    if (!changed && ids.size === total) return { items, total };
  }
  throw new TaskApiError("collection_changed", "none");
}
