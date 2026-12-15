import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import {
  emitTaskerStructuredLogBestEffort,
  emitTaskerStructuredLog,
  type TaskerStructuredLogWriter,
} from "../observability.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export type TaskerSearchType = "all" | "tasks" | "comments" | "activities";

export type TaskerSearchResult = {
  id: string;
  type: "task" | "comment" | "activity";
  title: string;
  description?: string;
  content?: string;
  taskId: string;
  taskNumber: number;
  taskKey: string;
  priority?: string;
  status?: string;
  actorName?: string;
  createdAt: string;
  relevanceScore: number;
};

export type TaskerSearchResponse = {
  results: TaskerSearchResult[];
  totalCount: number;
  searchQuery: string;
};

export interface TaskerSearchService {
  search(
    context: TaskerAuthorizationContext,
    input: { query: string; type: TaskerSearchType; limit: number },
  ): Promise<TaskerSearchResponse>;
}

const parseSearch = (
  url: string,
):
  | { query: string; type: TaskerSearchType; limit: number }
  | { error: string } => {
  const params = new URL(url).searchParams;
  const query = params.get("q")?.trim() ?? "";
  if (query.length < 2 || query.length > 200) {
    return { error: "q must contain from 2 through 200 characters." };
  }
  const rawType = params.get("type") ?? "all";
  if (
    rawType !== "all" &&
    rawType !== "tasks" &&
    rawType !== "comments" &&
    rawType !== "activities"
  ) {
    return { error: "type must be all, tasks, comments, or activities." };
  }
  const rawLimit = params.get("limit");
  const limit = rawLimit === null ? 20 : Number(rawLimit);
  if (!Number.isInteger(limit) || limit < 1 || limit > 50) {
    return { error: "limit must be an integer from 1 through 50." };
  }
  return { query, type: rawType, limit };
};

export const createTaskerSearchRoutes = (
  service: TaskerSearchService,
  options: {
    now?: () => number;
    emitStructuredLog?: TaskerStructuredLogWriter;
  } = {},
) => {
  const routes = new Hono<TaskerHonoEnvironment>();
  routes.get("/", async (context) => {
    const input = parseSearch(context.req.url);
    if ("error" in input) return context.json({ error: input.error }, 400);
    const now = options.now ?? Date.now;
    const startedAt = now();
    const authorization = context.get("taskerAuthorization");
    const response = await service.search(authorization, input);
    emitTaskerStructuredLogBestEffort(
      options.emitStructuredLog ?? emitTaskerStructuredLog,
      {
        event: "tasker.search.completed",
        projectPublicId: authorization.projectPublicId,
        queryLength: input.query.length,
        type: input.type,
        resultCount: response.results.length,
        elapsedMs: now() - startedAt,
      },
    );
    return context.json(response);
  });
  return routes;
};
