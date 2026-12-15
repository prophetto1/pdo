import { and, eq, inArray } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerDatabase } from "../database/session-store.js";
import { resolveTaskerProjectAccess } from "../current-project-membership.js";
import {
  liaOrganizationMembershipTable,
  liaOrganizationTable,
  liaProjectMembershipTable,
  liaProjectTable,
  projectSettingsTable,
  taskTable,
} from "../database/schema.js";
import { deriveTaskKey } from "../task-settings/service.js";
import { withProjectTransaction } from "../project-transaction-lock.js";
import type { ProjectView } from "./routes.js";

export class DrizzleProjectService {
  constructor(
    private readonly database: TaskerDatabase,
    private readonly moveEnabled = false,
  ) {}

  private async getProjectFromDatabase(
    database: TaskerDatabase,
    context: TaskerAuthorizationContext,
  ): Promise<ProjectView> {
    const [project] = await database
      .select({
        id: liaProjectTable.projectPublicId,
        name: liaProjectTable.name,
        description: liaProjectTable.description,
        status: liaProjectTable.status,
        createdAt: liaProjectTable.createdAt,
        archivedAt: liaProjectTable.archivedAt,
        taskKey: projectSettingsTable.taskKey,
      })
      .from(liaProjectTable)
      .leftJoin(
        projectSettingsTable,
        eq(projectSettingsTable.projectId, liaProjectTable.id),
      )
      .where(
        and(
          eq(liaProjectTable.id, context.projectInternalId),
          eq(liaProjectTable.organizationId, context.organizationInternalId),
        ),
      )
      .limit(1);

    if (!project) {
      throw new HTTPException(404, { message: "Project not found" });
    }

    const tasks = await database
      .select({ status: taskTable.status, dueDate: taskTable.dueDate })
      .from(taskTable)
      .where(eq(taskTable.projectId, context.projectInternalId));
    const completedTasks = tasks.filter(
      (task) => task.status === "done" || task.status === "archived",
    ).length;
    const earliestDueDate = tasks.reduce<Date | null>((earliest, task) => {
      if (!task.dueDate) return earliest;
      if (!earliest || task.dueDate < earliest) return task.dueDate;
      return earliest;
    }, null);

    return {
      id: project.id,
      workspaceId: context.organizationPublicId,
      slug:
        project.taskKey ?? deriveTaskKey(project.name, context.projectPublicId),
      icon: null,
      name: project.name,
      description: project.description,
      createdAt: project.createdAt.toISOString(),
      isPublic: false,
      archivedAt: project.archivedAt?.toISOString() ?? null,
      statistics: {
        completionPercentage:
          tasks.length > 0
            ? Math.round((completedTasks / tasks.length) * 100)
            : 0,
        totalTasks: tasks.length,
        dueDate: earliestDueDate?.toISOString() ?? null,
      },
    };
  }

  async getProject(
    context: TaskerAuthorizationContext,
    requestedProjectPublicId = context.projectPublicId,
  ): Promise<ProjectView> {
    if (requestedProjectPublicId === context.projectPublicId) {
      return withProjectTransaction(
        this.database,
        context,
        "read",
        (database, liveContext) =>
          this.getProjectFromDatabase(database, liveContext),
      );
    }
    if (!this.moveEnabled) {
      throw new HTTPException(403, {
        message: "Cross-project task move is not enabled in this lane.",
      });
    }
    return withProjectTransaction(
      this.database,
      context,
      "write",
      async (database, sourceContext) => {
        const destinationContext = await resolveTaskerProjectAccess(
          database,
          sourceContext,
          {
            access: "write",
            projectPublicId: requestedProjectPublicId,
            lockAuthorityRows: true,
          },
        );
        return this.getProjectFromDatabase(database, destinationContext);
      },
    );
  }

  async listProjects(
    context: TaskerAuthorizationContext,
  ): Promise<ProjectView[]> {
    if (!this.moveEnabled) return [await this.getProject(context)];
    return withProjectTransaction(
      this.database,
      context,
      "read",
      async (database, sourceContext) => {
        if (sourceContext.membershipRole === "viewer") {
          return [await this.getProjectFromDatabase(database, sourceContext)];
        }
        const projects = await database
      .select({
        projectInternalId: liaProjectTable.id,
        projectPublicId: liaProjectTable.projectPublicId,
        membershipRole: liaProjectMembershipTable.role,
      })
      .from(liaProjectTable)
      .innerJoin(
        liaOrganizationTable,
        and(
          eq(liaOrganizationTable.id, liaProjectTable.organizationId),
          eq(liaOrganizationTable.status, "active"),
        ),
      )
      .innerJoin(
        liaOrganizationMembershipTable,
        and(
          eq(
            liaOrganizationMembershipTable.organizationId,
            liaProjectTable.organizationId,
          ),
          eq(liaOrganizationMembershipTable.userId, sourceContext.userId),
          eq(liaOrganizationMembershipTable.status, "active"),
        ),
      )
      .innerJoin(
        liaProjectMembershipTable,
        and(
          eq(liaProjectMembershipTable.projectId, liaProjectTable.id),
          eq(
            liaProjectMembershipTable.organizationId,
            liaProjectTable.organizationId,
          ),
          eq(liaProjectMembershipTable.userId, sourceContext.userId),
          eq(liaProjectMembershipTable.status, "active"),
          inArray(liaProjectMembershipTable.role, ["owner", "editor"]),
        ),
      )
      .where(
        and(
          eq(
            liaProjectTable.organizationId,
            sourceContext.organizationInternalId,
          ),
          eq(liaProjectTable.status, "active"),
        ),
      );
        return Promise.all(
          projects.map((project) =>
            this.getProjectFromDatabase(database, {
              ...sourceContext,
              projectInternalId: project.projectInternalId,
              projectPublicId: project.projectPublicId,
              membershipRole:
                project.membershipRole as TaskerAuthorizationContext["membershipRole"],
            }),
          ),
        );
      },
    );
  }
}
