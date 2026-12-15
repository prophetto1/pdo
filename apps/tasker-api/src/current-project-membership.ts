import { and, eq, inArray } from "drizzle-orm";
import { HTTPException } from "hono/http-exception";

import type { TaskerAuthorizationContext } from "./app.js";
import type { TaskerDatabase } from "./database/session-store.js";
import { checkLockedCredential, resolveLockedProjectAccess } from "./database/authority.js";
import {
  liaOrganizationMembershipTable,
  liaOrganizationTable,
  liaProjectMembershipTable,
  liaProjectTable,
} from "./database/schema.js";

export type CurrentProjectMembershipAccess = "read" | "write";

export type TaskerProjectAccessRequest = {
  access: CurrentProjectMembershipAccess;
  projectPublicId?: string;
  projectInternalId?: string;
  lockAuthorityRows?: boolean;
};

export const resolveTaskerProjectAccess = async (
  database: TaskerDatabase,
  context: TaskerAuthorizationContext,
  request: TaskerProjectAccessRequest,
): Promise<TaskerAuthorizationContext> => {
  const allowedRoles =
    request.access === "write"
      ? (["owner", "editor"] as const)
      : (["owner", "editor", "viewer"] as const);
  const explicitProject =
    request.projectPublicId !== undefined ||
    request.projectInternalId !== undefined;
  const projectPublicId = explicitProject
    ? request.projectPublicId
    : context.projectPublicId;
  const projectInternalId = explicitProject
    ? request.projectInternalId
    : context.projectInternalId;

  const conditions = [
    eq(liaOrganizationTable.id, context.organizationInternalId),
    eq(liaOrganizationTable.publicId, context.organizationPublicId),
    eq(liaOrganizationTable.status, "active"),
    eq(liaOrganizationMembershipTable.userId, context.userId),
    eq(liaOrganizationMembershipTable.status, "active"),
    eq(liaProjectTable.organizationId, context.organizationInternalId),
    eq(liaProjectTable.status, "active"),
    eq(liaProjectMembershipTable.userId, context.userId),
    eq(liaProjectMembershipTable.status, "active"),
    inArray(liaProjectMembershipTable.role, allowedRoles),
  ];
  if (projectPublicId !== undefined) {
    conditions.push(eq(liaProjectTable.projectPublicId, projectPublicId));
  }
  if (projectInternalId !== undefined) {
    conditions.push(eq(liaProjectTable.id, projectInternalId));
  }

  const query = database
    .select({
      organizationPublicId: liaOrganizationTable.publicId,
      organizationInternalId: liaOrganizationTable.id,
      projectPublicId: liaProjectTable.projectPublicId,
      projectInternalId: liaProjectTable.id,
      membershipRole: liaProjectMembershipTable.role,
    })
    .from(liaOrganizationTable)
    .innerJoin(
      liaOrganizationMembershipTable,
      eq(
        liaOrganizationMembershipTable.organizationId,
        liaOrganizationTable.id,
      ),
    )
    .innerJoin(
      liaProjectTable,
      eq(liaProjectTable.organizationId, liaOrganizationTable.id),
    )
    .innerJoin(
      liaProjectMembershipTable,
      and(
        eq(liaProjectMembershipTable.organizationId, liaOrganizationTable.id),
        eq(liaProjectMembershipTable.projectId, liaProjectTable.id),
      ),
    )
    .where(and(...conditions))
    .limit(1);

  const [access] =
    (request.lockAuthorityRows ?? request.access === "write")
      ? await resolveLockedProjectAccess(database, context, {
          access: request.access, projectInternalId, projectPublicId,
        })
      : await query;
  if (!access) {
    if (context.credentialId && request.access === "write") {
      await resolveTaskerProjectAccess(database, context, { ...request, access: "read" });
    }
    if (context.credentialId && request.access === "read") {
      throw new HTTPException(404, { message: "Project not found." });
    }
    throw new HTTPException(403, {
      message:
        request.access === "write"
          ? "Current Lia project editor membership is required"
          : "Current Lia project membership is required",
    });
  }

  if (context.credentialId && (
    (context.sessionExpiresAt && context.sessionExpiresAt.getTime() <= Date.now()) ||
    !await checkLockedCredential(database, context.userId, "user_session", context.credentialId)
  )) {
    throw new HTTPException(401, { message: "Tasker session is invalid or expired." });
  }

  return {
    ...context,
    ...access,
    membershipRole: access.membershipRole as TaskerAuthorizationContext["membershipRole"],
  };
};

export const assertCurrentProjectMembership = async (
  database: TaskerDatabase,
  context: TaskerAuthorizationContext,
  access: CurrentProjectMembershipAccess,
): Promise<void> => {
  await resolveTaskerProjectAccess(database, context, { access });
};
