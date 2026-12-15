import { and, eq } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "../app.js";
import { assertCurrentProjectMembership } from "../current-project-membership.js";
import type { TaskerDatabase } from "../database/session-store.js";
import {
  liaProjectTable,
  projectSettingsTable,
} from "../database/schema.js";
import { withProjectWriteTransaction } from "../project-transaction-lock.js";
import {
  isValidTaskKey,
  normalizeTaskKey,
  type TaskSettingsView,
} from "./routes.js";

export const deriveTaskKey = (
  projectName: string,
  projectPublicId: string,
): string => {
  const words = projectName.toUpperCase().match(/[A-Z0-9]+/g) ?? [];
  const compact = words.join("");
  const initials = words.map((word) => word[0]).join("");
  let candidate = (words.length > 1 ? initials : compact).slice(0, 8);
  if (candidate.length < 2) {
    candidate = `${candidate}${projectPublicId.toUpperCase().replace(/[^A-Z0-9]/g, "")}`.slice(
      0,
      8,
    );
  }
  if (candidate.length < 2) candidate = "TS";
  return candidate;
};

export class DrizzleTaskSettingsService {
  constructor(private readonly database: TaskerDatabase) {}

  async getSettings(
    context: TaskerAuthorizationContext,
  ): Promise<TaskSettingsView> {
    await assertCurrentProjectMembership(this.database, context, "read");
    const [settings] = await this.database
      .select({ taskKey: projectSettingsTable.taskKey })
      .from(projectSettingsTable)
      .where(eq(projectSettingsTable.projectId, context.projectInternalId))
      .limit(1);
    if (settings) {
      return { projectId: context.projectPublicId, taskKey: settings.taskKey };
    }

    const [project] = await this.database
      .select({ name: liaProjectTable.name })
      .from(liaProjectTable)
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
    return {
      projectId: context.projectPublicId,
      taskKey: deriveTaskKey(project.name, context.projectPublicId),
    };
  }

  async updateTaskKey(
    context: TaskerAuthorizationContext,
    rawTaskKey: string,
  ): Promise<TaskSettingsView> {
    await assertCurrentProjectMembership(this.database, context, "write");
    const taskKey = normalizeTaskKey(rawTaskKey);
    if (!isValidTaskKey(taskKey)) {
      throw new HTTPException(400, {
        message: "Task key must contain 2-8 letters or digits.",
      });
    }

    return withProjectWriteTransaction(
      this.database,
      context,
      async (database, liveContext) => {
        const [settings] = await database
          .insert(projectSettingsTable)
          .values({ projectId: liveContext.projectInternalId, taskKey })
          .onConflictDoUpdate({
            target: projectSettingsTable.projectId,
            set: { taskKey, updatedAt: new Date() },
          })
          .returning({ taskKey: projectSettingsTable.taskKey });
        if (!settings) {
          throw new HTTPException(500, {
            message: "Failed to save Tasker settings",
          });
        }
        return {
          projectId: liveContext.projectPublicId,
          taskKey: settings.taskKey,
        };
      },
    );
  }
}
