import { Hono } from "hono";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerHonoEnvironment } from "../session-auth.js";

export type ProjectView = {
  id: string;
  workspaceId: string;
  slug: string;
  icon: string | null;
  name: string;
  description: string | null;
  createdAt: string;
  isPublic: boolean;
  archivedAt: string | null;
  statistics: {
    completionPercentage: number;
    totalTasks: number;
    dueDate: string | null;
  };
};

export interface ProjectService {
  listProjects(context: TaskerAuthorizationContext): Promise<ProjectView[]>;
  getProject(
    context: TaskerAuthorizationContext,
    requestedProjectPublicId?: string,
  ): Promise<ProjectView>;
}

const scopeForbidden = () => ({
  error: "Tasker session does not match the requested Lia project.",
});

export const createProjectRoutes = (service: ProjectService) => {
  const routes = new Hono<TaskerHonoEnvironment>();

  routes.get("/", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (context.req.query("workspaceId") !== authorization.organizationPublicId) {
      return context.json(scopeForbidden(), 403);
    }
    return context.json(await service.listProjects(authorization));
  });

  routes.get("/:id", async (context) => {
    const authorization = context.get("taskerAuthorization");
    if (context.req.query("workspaceId") !== authorization.organizationPublicId) {
      return context.json(scopeForbidden(), 403);
    }
    return context.json(
      await service.getProject(authorization, context.req.param("id")),
    );
  });

  return routes;
};
