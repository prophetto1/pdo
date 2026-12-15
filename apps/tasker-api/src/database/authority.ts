import { sql } from "drizzle-orm";

import type { TaskerAuthorizationContext } from "../app.js";
import type { TaskerDatabase } from "./session-store.js";

export type TaskAuthorityHelper = "project" | "credential" | "assignee" | "recipients";
export type TaskAuthorityObserver = Readonly<{
  isCurrent(): boolean;
  begin(kind: TaskAuthorityHelper): Readonly<{ finish(result: "success" | "failed"): void }>;
}>;
const observations = new WeakMap<object, { observer: TaskAuthorityObserver }>();

/** Exact transaction capability only; no account/pool/global request context. */
export function bindTaskAuthorityObservation(transaction: object, observer: TaskAuthorityObserver) {
  if (observations.has(transaction)) return () => {};
  try { if (!observer.isCurrent()) return () => {}; } catch { return () => {}; }
  const binding = { observer };
  observations.set(transaction, binding);
  return () => {
    if (observations.get(transaction) === binding) observations.delete(transaction);
  };
}

async function observedHelper<T>(database: TaskerDatabase, kind: TaskAuthorityHelper,
  query: () => T | PromiseLike<T>): Promise<T> {
  const binding = observations.get(database);
  let observation: ReturnType<TaskAuthorityObserver["begin"]> | undefined;
  try {
    if (binding?.observer.isCurrent()) observation = binding.observer.begin(kind);
  } catch { /* Observation must not decide whether the original query runs. */ }
  const finish = (result: "success" | "failed") => {
    try {
      if (binding && observations.get(database) === binding && binding.observer.isCurrent()) {
        // Consume a rejecting observer too, without allowing it into the SQL promise.
        void Promise.resolve(observation?.finish(result)).catch(() => undefined);
      }
    } catch { /* No raw error output or query outcome replacement. */ }
  };
  try {
    const value = await query();
    finish("success");
    return value;
  } catch (error) {
    finish("failed");
    throw error;
  }
}

/** Lia owns these functions and their narrow row-lock privileges. The caller
 * must use the domain transaction so authority locks survive through commit. */
export const resolveLockedProjectAccess = (
  database: TaskerDatabase,
  context: Pick<TaskerAuthorizationContext, "userId" | "organizationInternalId" | "organizationPublicId">,
  request: {
    access: "read" | "write";
    projectInternalId: string | undefined;
    projectPublicId: string | undefined;
  },
) => observedHelper(database, "project", () => database.select({
  organizationPublicId: sql<string>`organization_public_id`,
  organizationInternalId: sql<string>`organization_internal_id`,
  projectPublicId: sql<string>`project_public_id`,
  projectInternalId: sql<string>`project_internal_id`,
  membershipRole: sql<string>`membership_role`,
}).from(sql`tasker_authority.resolve_project_access_v1(
  ${context.userId}::uuid, ${context.organizationInternalId}::uuid,
  ${context.organizationPublicId}::text, ${request.projectInternalId ?? null}::uuid,
  ${request.projectPublicId ?? null}::text, ${request.access}::text, true
)`));

/** Credential row IDs are not secrets or permission; the helper checks and locks
 * the current active user and exact credential inside the caller's transaction. */
export const checkLockedCredential = async (
  database: TaskerDatabase,
  userId: string,
  kind: "user_session" | "user_api_key",
  credentialId: string,
): Promise<boolean> => observedHelper(database, "credential", async () => {
  // persistence-contract: raw-sql-ok - invokes only the Lia-owned fixed credential lock helper.
  const result = await database.execute<{ accepted: boolean }>(sql`
    select tasker_authority.check_credential_v1(
      ${userId}::uuid, ${kind}::text, ${credentialId}::uuid
    ) as accepted`);
  return result.rows[0]?.accepted === true;
});

export const resolveLockedAssignee = (
  database: TaskerDatabase,
  context: TaskerAuthorizationContext,
  userId: string,
) => observedHelper(database, "assignee", () => database.select({
  id: sql<string>`user_id`,
  name: sql<string>`display_name`,
}).from(sql`tasker_authority.resolve_assignee_v1(
  ${context.organizationInternalId}::uuid, ${context.projectInternalId}::uuid,
  ${userId}::uuid
)`));

export const resolveLockedRecipients = (
  database: TaskerDatabase,
  context: TaskerAuthorizationContext,
  userIds: readonly string[],
) => observedHelper(database, "recipients", () => database.select({ userId: sql<string>`user_id` })
  .from(sql`tasker_authority.resolve_notification_recipients_v1(
    ${context.organizationInternalId}::uuid, ${context.projectInternalId}::uuid,
    ARRAY[${sql.join(userIds.map((id) => sql`${id}::uuid`), sql`, `)}]::uuid[]
  )`));
