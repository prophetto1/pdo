import { and, eq, gt } from "drizzle-orm";
import type { NodePgDatabase } from "drizzle-orm/node-postgres";

import type {
  TaskerMembershipRole,
  TaskerSession,
  TaskerSessionStore,
} from "../app.js";
import type { TaskerSessionReader } from "../session-auth.js";
import * as schema from "./schema.js";
import { serviceSessionTable } from "./schema.js";

export type TaskerDatabase = NodePgDatabase<typeof schema>;

export class DrizzleTaskerSessionStore
  implements TaskerSessionStore, TaskerSessionReader
{
  constructor(private readonly database: TaskerDatabase) {}

  async create(session: TaskerSession): Promise<void> {
    await this.database.insert(serviceSessionTable).values({
      sessionTokenHash: session.sessionTokenHash,
      userId: session.userId,
      organizationId: session.organizationInternalId,
      organizationPublicId: session.organizationPublicId,
      projectId: session.projectInternalId,
      projectPublicId: session.projectPublicId,
      membershipRole: session.membershipRole,
      pdoAuthSessionId: session.credentialId,
      expiresAt: session.expiresAt,
    });
  }

  async findActiveByTokenHash(
    sessionTokenHash: string,
    now: Date,
  ): Promise<TaskerSession | null> {
    const [session] = await this.database
      .select({
        sessionTokenHash: serviceSessionTable.sessionTokenHash,
        userId: serviceSessionTable.userId,
        organizationPublicId: serviceSessionTable.organizationPublicId,
        organizationInternalId: serviceSessionTable.organizationId,
        projectPublicId: serviceSessionTable.projectPublicId,
        projectInternalId: serviceSessionTable.projectId,
        membershipRole: serviceSessionTable.membershipRole,
        pdoAuthSessionId: serviceSessionTable.pdoAuthSessionId,
        expiresAt: serviceSessionTable.expiresAt,
      })
      .from(serviceSessionTable)
      .where(
        and(
          eq(serviceSessionTable.sessionTokenHash, sessionTokenHash),
          gt(serviceSessionTable.expiresAt, now),
        ),
      )
      .limit(1);

    if (!session) {
      return null;
    }

    const { pdoAuthSessionId, ...fields } = session;
    return {
      ...fields,
      credentialId: pdoAuthSessionId ?? undefined,
      membershipRole: session.membershipRole as TaskerMembershipRole,
    };
  }
}
