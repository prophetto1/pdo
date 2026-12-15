import { createHash } from "node:crypto";

import type { Context, MiddlewareHandler } from "hono";
import { getCookie } from "hono/cookie";

import type { TaskerAuthorizationContext, TaskerSession } from "./app.js";
import {
  LiaAuthorizationExchangeError,
  type LiaApiKeyContextResolver,
} from "./lia-client.js";

const SESSION_COOKIE_NAME = "lia_tasker_session";

export type TaskerHonoEnvironment = {
  Variables: {
    taskerAuthorization: TaskerAuthorizationContext;
    taskerSession: TaskerSession;
  };
};

export interface TaskerSessionReader {
  findActiveByTokenHash(
    sessionTokenHash: string,
    now: Date,
  ): Promise<TaskerSession | null>;
}

export interface TaskerSessionMiddlewareOptions {
  sessionStore: TaskerSessionReader;
  apiKeyContextResolver?: LiaApiKeyContextResolver;
  now?: () => Date;
  pdoBrowser?: boolean;
}

const hashSessionToken = (token: string) =>
  createHash("sha256").update(token, "utf8").digest("hex");

const authorizationContextFromSession = (
  session: TaskerSession,
): TaskerAuthorizationContext => ({
  userId: session.userId,
  organizationPublicId: session.organizationPublicId,
  organizationInternalId: session.organizationInternalId,
  projectPublicId: session.projectPublicId,
  projectInternalId: session.projectInternalId,
  membershipRole: session.membershipRole,
  credentialId: session.credentialId,
  sessionExpiresAt: session.expiresAt,
});

export function pdoSessionCookieName(organization: string, project: string) {
  const scopeHash = createHash("sha256").update(JSON.stringify([organization, project]))
    .digest("hex").slice(0, 32);
  return `pdo_tasker_${scopeHash}`;
}

function pdoCookieFromRequest(context: Context<TaskerHonoEnvironment>) {
  const organization = context.req.header("x-lia-organization-public-id")
    ?? context.req.query("organization");
  const project = context.req.header("x-lia-project-public-id")
    ?? context.req.param("projectId");
  return organization && project
    ? getCookie(context, pdoSessionCookieName(organization, project))?.trim()
    : undefined;
}

/**
 * Cookie for browser Tasker surfaces; Bearer `liats_…` for agent MCP / scripts.
 * Cookie wins when both are present so browser cookies stay authoritative.
 */
export const resolveRawTaskerSessionToken = (
  context: Context<TaskerHonoEnvironment>,
): string | null => {
  const cookieToken = getCookie(context, SESSION_COOKIE_NAME)?.trim();
  if (cookieToken) return cookieToken;

  const authorization = context.req.header("authorization")?.trim() ?? "";
  const bearerMatch = /^Bearer\s+(\S+)$/i.exec(authorization);
  if (!bearerMatch) return null;
  const token = bearerMatch[1]?.trim() ?? "";
  if (!token.startsWith("liats_")) return null;
  return token;
};

export const resolveTaskerSessionFromRequest = async (
  context: Context<TaskerHonoEnvironment>,
  { sessionStore, now = () => new Date(), pdoBrowser }: TaskerSessionMiddlewareOptions,
): Promise<TaskerSession | null> => {
  const rawSessionToken = pdoBrowser
    ? pdoCookieFromRequest(context)
    : resolveRawTaskerSessionToken(context);
  if (!rawSessionToken) return null;

  const checkedAt = now();
  const session = await sessionStore.findActiveByTokenHash(
    hashSessionToken(rawSessionToken),
    checkedAt,
  );
  if (!session || session.expiresAt.getTime() <= checkedAt.getTime()) {
    return null;
  }
  return session;
};

export const resolveTaskerAuthorizationFromCookie = async (
  context: Context<TaskerHonoEnvironment>,
  options: TaskerSessionMiddlewareOptions,
): Promise<TaskerAuthorizationContext | null> => {
  const session = await resolveTaskerSessionFromRequest(context, options);
  return session ? authorizationContextFromSession(session) : null;
};

export const createTaskerSessionMiddleware = ({
  sessionStore,
  apiKeyContextResolver,
  now = () => new Date(),
  pdoBrowser,
}: TaskerSessionMiddlewareOptions): MiddlewareHandler<TaskerHonoEnvironment> =>
  async (context, next) => {
    const cookieToken = getCookie(context, SESSION_COOKIE_NAME)?.trim();
    const authorizationHeader = context.req.header("authorization")?.trim() ?? "";
    const bearerMatch = /^Bearer\s+(\S+)$/i.exec(authorizationHeader);
    const bearerToken = bearerMatch?.[1]?.trim() ?? "";
    const apiKey = !pdoBrowser && !cookieToken && bearerToken.startsWith("liak_") ? bearerToken : null;
    const organizationPublicId = context.req.header(
      "x-lia-organization-public-id",
    );
    const projectPublicId = context.req.header("x-lia-project-public-id");

    let authorization: TaskerAuthorizationContext | null = null;
    if (apiKey) {
      if (!apiKeyContextResolver || !organizationPublicId || !projectPublicId) {
        return context.json(
          { error: "Tasker API key requires Lia organization and project context." },
          401,
        );
      }
      try {
        authorization = await apiKeyContextResolver(
          apiKey,
          organizationPublicId,
          projectPublicId,
        );
      } catch (error) {
        if (error instanceof LiaAuthorizationExchangeError) {
          return new Response(JSON.stringify({ error: error.message }), {
            status: error.status,
            headers: { "content-type": "application/json; charset=UTF-8" },
          });
        }
        throw error;
      }
    } else {
      authorization = await resolveTaskerAuthorizationFromCookie(context, {
        sessionStore,
        now,
        pdoBrowser,
      });
    }
    if (!authorization) {
      return context.json(
        { error: "Tasker session is invalid or expired." },
        401,
      );
    }

    if (
      organizationPublicId !== authorization.organizationPublicId ||
      projectPublicId !== authorization.projectPublicId
    ) {
      return context.json(
        { error: "Tasker session does not match the requested project." },
        pdoBrowser ? 404 : 403,
      );
    }

    context.set("taskerAuthorization", authorization);
    await next();
  };
