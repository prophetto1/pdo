import { and, eq } from "drizzle-orm";

import type { TaskerAuthorizationContext } from "../app.js";
import {
  externalLinkTable,
  taskTable,
} from "../database/schema.js";
import type { TaskerDatabase } from "../database/session-store.js";
import { withProjectTransaction } from "../project-transaction-lock.js";
import type { ExternalLinkView } from "./routes.js";

export class DrizzleExternalLinkService {
  constructor(private readonly database: TaskerDatabase) {}

  async listTaskExternalLinks(
    context: TaskerAuthorizationContext,
    taskId: string,
  ): Promise<ExternalLinkView[]> {
    return withProjectTransaction(
      this.database,
      context,
      "read",
      async (database, liveContext) => {
        const links = await database
          .select({
            id: externalLinkTable.id,
            taskId: externalLinkTable.taskId,
            integrationId: externalLinkTable.integrationId,
            resourceType: externalLinkTable.resourceType,
            externalId: externalLinkTable.externalId,
            url: externalLinkTable.url,
            title: externalLinkTable.title,
            metadata: externalLinkTable.metadata,
            createdAt: externalLinkTable.createdAt,
            updatedAt: externalLinkTable.updatedAt,
          })
          .from(externalLinkTable)
          .innerJoin(taskTable, eq(externalLinkTable.taskId, taskTable.id))
          .where(
            and(
              eq(externalLinkTable.taskId, taskId),
              eq(taskTable.projectId, liveContext.projectInternalId),
            ),
          );

        return links.map((link) => ({
          ...link,
          createdAt: link.createdAt.toISOString(),
          updatedAt: link.updatedAt.toISOString(),
        }));
      },
    );
  }
}
