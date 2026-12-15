import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export type ExternalLinkView = {
  id: string;
  taskId: string;
  integrationId: string | null;
  resourceType: string;
  externalId: string;
  url: string;
  title: string | null;
  metadata: Record<string, unknown> | null;
  createdAt: string;
  updatedAt: string;
};

export interface ExternalLinkService {
  listTaskExternalLinks(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<ExternalLinkView[]>;
}

export const createExternalLinkRoutes = (service: ExternalLinkService) => {
  const routes = new Hono<TaskerHonoEnvironment>();
  routes.get("/task/:taskId", async (context) =>
    context.json(
      await service.listTaskExternalLinks(
        context.get("taskerAuthorization"),
        context.req.param("taskId"),
      ),
    ),
  );
  return routes;
};
