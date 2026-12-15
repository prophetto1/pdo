import { createHash, randomBytes } from "node:crypto";

import { Hono, type Context } from "hono";
import { getCookie, setCookie } from "hono/cookie";
import { cors } from "hono/cors";

import {
  createActivityRoutes,
  type ActivityService,
} from "./activity/routes.js";
import { createColumnRoutes, type ColumnService } from "./column/routes.js";
import {
  createExternalLinkRoutes,
  type ExternalLinkService,
} from "./external-link/routes.js";
import { createLabelRoutes, type LabelService } from "./label/routes.js";
import { LiaAuthorizationExchangeError } from "./lia-client.js";
import type { LiaApiKeyContextResolver } from "./lia-client.js";
import { createNoteRoutes, type NoteService } from "./note/routes.js";
import {
  createNoteSceneRoutes,
  type NoteSceneService,
} from "./note-scene/routes.js";
import {
  createNotificationRoutes,
  type NotificationService,
} from "./notification/routes.js";
import {
  createPortabilityRoutes,
  type TaskerPortabilityService,
} from "./portability/routes.js";
import { createProjectRoutes, type ProjectService } from "./project/routes.js";
import {
  createTaskerSearchRoutes,
  type TaskerSearchService,
} from "./search/routes.js";
import {
  createTaskerSessionMiddleware,
  pdoSessionCookieName,
  type TaskerHonoEnvironment,
  type TaskerSessionReader,
} from "./session-auth.js";
import {
  createTaskRelationRoutes,
  type TaskRelationService,
} from "./task-relation/routes.js";
import {
  createTaskSettingsRoutes,
  type TaskSettingsService,
} from "./task-settings/routes.js";
import { createTaskRoutes, type TaskService } from "./task/routes.js";

const SESSION_COOKIE_NAME = "lia_tasker_session";
/** Browser Tasker surface sessions (cookie). */
const SESSION_TTL_SECONDS = 15 * 60;
/** Headless agent / MCP sessions (Bearer). Longer so fleets do not thrash mint. */
const AGENT_SESSION_TTL_SECONDS = 12 * 60 * 60;
const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

const exactRequestOrigin = (
  originHeader: string | undefined,
  refererHeader: string | undefined,
): string | null => {
  if (originHeader !== undefined) {
    if (originHeader === "null") return null;
    try {
      const parsed = new URL(originHeader);
      if (
        (parsed.protocol !== "https:" && parsed.protocol !== "http:") ||
        parsed.origin !== originHeader
      ) {
        return null;
      }
      if (refererHeader !== undefined) {
        const referer = new URL(refererHeader);
        if (referer.origin !== parsed.origin) return null;
      }
      return parsed.origin;
    } catch {
      return null;
    }
  }

  if (refererHeader === undefined) return null;
  try {
    const referer = new URL(refererHeader);
    if (referer.protocol !== "https:" && referer.protocol !== "http:") {
      return null;
    }
    return referer.origin;
  } catch {
    return null;
  }
};

export type TaskerMembershipRole = "owner" | "editor" | "viewer";

export interface TaskerAuthorizationContext {
  userId: string;
  organizationPublicId: string;
  organizationInternalId: string;
  projectPublicId: string;
  projectInternalId: string;
  membershipRole: TaskerMembershipRole;
  credentialId?: string;
  sessionExpiresAt?: Date;
}

export interface TaskerSession extends TaskerAuthorizationContext {
  sessionTokenHash: string;
  expiresAt: Date;
}

export interface TaskerSessionStore {
  create(session: TaskerSession): Promise<void>;
}

export type TaskerProjectAccessResolver = (
  context: TaskerAuthorizationContext,
  access: "read" | "write",
) => Promise<TaskerAuthorizationContext>;

export interface CreateTaskerAppOptions {
  redeemAuthorizationCode(
    authorizationCode: string,
  ): Promise<TaskerAuthorizationContext>;
  sessionStore: TaskerSessionStore;
  sessionReader?: TaskerSessionReader;
  resolveApiKeyContext?: LiaApiKeyContextResolver;
  resolveProjectAccess?: TaskerProjectAccessResolver;
  services?: Partial<{
    activity: ActivityService;
    column: ColumnService;
    externalLink: ExternalLinkService;
    label: LabelService;
    note: NoteService;
    noteScene: NoteSceneService;
    notification: NotificationService;
    portability: TaskerPortabilityService;
    project: ProjectService;
    search: TaskerSearchService;
    task: TaskService;
    taskRelation: TaskRelationService;
    taskSettings: TaskSettingsService;
  }>;
  now?: () => Date;
  generateSessionToken?: () => string;
  secureCookies?: boolean;
  allowedOrigins?: string[];
  /**
   * Public base URL of this Tasker deployment (no trailing slash).
   * Used for OAuth discovery metadata. Request host is used when empty.
   */
  publicBaseUrl?: string;
  pdoBrowser?: boolean;
  nativeRoutes?: Hono<TaskerHonoEnvironment>;
}

const hashSessionToken = (token: string) =>
  createHash("sha256").update(token, "utf8").digest("hex");

const createSessionToken = () => `liats_${randomBytes(32).toString("base64url")}`;

export const createTaskerApp = ({
  redeemAuthorizationCode,
  sessionStore,
  sessionReader,
  resolveApiKeyContext,
  resolveProjectAccess,
  services,
  now = () => new Date(),
  generateSessionToken = createSessionToken,
  secureCookies = true,
  allowedOrigins = [],
  publicBaseUrl = "",
  pdoBrowser = false,
  nativeRoutes,
}: CreateTaskerAppOptions) => {
  const app = new Hono<TaskerHonoEnvironment>();

  app.use("*", async (context, next) => {
    if (!UNSAFE_METHODS.has(context.req.method) || allowedOrigins.length === 0) {
      await next();
      return;
    }

    const cookieToken = getCookie(context, SESSION_COOKIE_NAME)?.trim();
    const authorization = context.req.header("authorization")?.trim() ?? "";
    const bearerAuthorizationCode = /^Bearer\s+liatac_\S+$/i.test(authorization);
    const isExchange = context.req.path === "/api/auth/exchange";
    const requiresBrowserOrigin = pdoBrowser || (isExchange
      ? !bearerAuthorizationCode
      : Boolean(cookieToken));
    if (!requiresBrowserOrigin) {
      await next();
      return;
    }

    const requestOrigin = exactRequestOrigin(
      context.req.header("origin"),
      context.req.header("referer"),
    );
    if (!requestOrigin || !allowedOrigins.includes(requestOrigin)) {
      return context.json({ error: "Tasker request origin is not allowed." }, 403);
    }
    await next();
  });

  app.use(
    "*",
    cors({
      origin: (origin) =>
        allowedOrigins.includes(origin) ? origin : undefined,
      credentials: true,
      allowHeaders: [
        "Content-Type",
        "Authorization",
        "Idempotency-Key",
        "Traceparent",
        "X-Kaneo-Window-Id",
        "X-Lia-Organization-Public-Id",
        "X-Lia-Project-Public-Id",
        "Mcp-Session-Id",
      ],
      allowMethods: ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
      exposeHeaders: ["Mcp-Session-Id", "Location", "Idempotency-Replayed",
        "X-Lia-Command-Id", "X-Lia-Reference-Id", "X-Lia-Task-Error-Code", "Retry-After"],
    }),
  );

  app.get("/health", (context) => context.json({ status: "ok" }));

  app.post("/api/auth/exchange", async (context) => {
    let body: unknown;

    try {
      body = await context.req.json();
    } catch {
      return context.json({ error: "A valid JSON body is required." }, 400);
    }

    const bearerAuthorizationCode = /^Bearer\s+(liatac_\S+)$/i.exec(
      context.req.header("authorization")?.trim() ?? "",
    )?.[1];
    const bodyAuthorizationCode =
      typeof body === "object" &&
      body !== null &&
      "authorizationCode" in body &&
      typeof body.authorizationCode === "string"
        ? body.authorizationCode.trim()
        : "";
    if (
      bearerAuthorizationCode &&
      bodyAuthorizationCode &&
      bearerAuthorizationCode !== bodyAuthorizationCode
    ) {
      return context.json({ error: "Conflicting authorization codes." }, 400);
    }
    const authorizationCode = bearerAuthorizationCode ?? bodyAuthorizationCode;

    const requestedClient =
      typeof body === "object" && body !== null && "client" in body
        ? body.client
        : undefined;
    if (requestedClient === "agent" && !bearerAuthorizationCode) {
      return context.json(
        {
          error:
            "Agent exchange requires the authorization code as a Bearer credential.",
        },
        400,
      );
    }
    if (
      requestedClient !== undefined &&
      requestedClient !== "agent" &&
      requestedClient !== "browser"
    ) {
      return context.json({ error: "Invalid Tasker exchange client." }, 400);
    }
    if (bearerAuthorizationCode && requestedClient === "browser") {
      return context.json(
        { error: "Bearer authorization codes are reserved for agent exchange." },
        400,
      );
    }
    const clientKind = bearerAuthorizationCode ? "agent" : "browser";
    if (pdoBrowser && (requestedClient !== "browser" || context.req.header("authorization"))) {
      return context.json({ error: "PDO Tasker requires browser exchange." }, 400);
    }

    if (!authorizationCode) {
      return context.json({ error: "authorizationCode is required." }, 400);
    }

    let authorizationContext: TaskerAuthorizationContext;
    try {
      authorizationContext = await redeemAuthorizationCode(authorizationCode);
    } catch (error) {
      if (error instanceof LiaAuthorizationExchangeError) {
        return new Response(JSON.stringify({ error: error.message }), {
          status: error.status,
          headers: { "content-type": "application/json; charset=UTF-8" },
        });
      }
      throw error;
    }
    if (resolveProjectAccess) {
      authorizationContext = await resolveProjectAccess(
        authorizationContext,
        "read",
      );
    }
    const rawSessionToken = generateSessionToken();
    const issuedAt = now();
    const ttlSeconds =
      clientKind === "agent" ? AGENT_SESSION_TTL_SECONDS : SESSION_TTL_SECONDS;
    const expiresAt = new Date(issuedAt.getTime() + ttlSeconds * 1000);

    await sessionStore.create({
      sessionTokenHash: hashSessionToken(rawSessionToken),
      ...authorizationContext,
      expiresAt,
    });

    if (clientKind === "browser") {
      const cookieName = pdoBrowser
        ? pdoSessionCookieName(authorizationContext.organizationPublicId, authorizationContext.projectPublicId)
        : SESSION_COOKIE_NAME;
      setCookie(context, cookieName, rawSessionToken, {
        httpOnly: true,
        maxAge: ttlSeconds,
        path: pdoBrowser ? "/api" : "/",
        sameSite: secureCookies ? "None" : "Lax",
        partitioned: pdoBrowser && secureCookies,
        secure: secureCookies,
      });
    }

    // Browser clients keep the raw token out of JSON (HttpOnly cookie only).
    // Agent / MCP clients need the raw token as Bearer — return only for client:"agent".
    if (clientKind === "agent") {
      return context.json({
        context: authorizationContext,
        sessionToken: rawSessionToken,
        expiresAt: expiresAt.toISOString(),
      });
    }

    const { credentialId, sessionExpiresAt, ...browserContext } = authorizationContext;
    context.header("Cache-Control", "no-store");
    return context.json({ context: browserContext });
  });

  if (services && Object.keys(services).length > 0) {
    if (!sessionReader) {
      throw new Error("A Tasker session reader is required for protected routes.");
    }
    const protectedApi = new Hono<TaskerHonoEnvironment>();
    const taskerSessionMiddleware = createTaskerSessionMiddleware({
      apiKeyContextResolver: resolveApiKeyContext,
      sessionStore: sessionReader,
      now,
      pdoBrowser,
    });
    protectedApi.use(
      "*",
      async (context, next) => {
        if (context.req.path.startsWith("/api/ws/")) {
          await next();
          return;
        }
        return taskerSessionMiddleware(context, async () => {
          if (resolveProjectAccess && !context.req.path.startsWith("/api/o/")) {
            const requiredAccess =
              context.req.method === "GET" ||
              context.req.method === "HEAD" ||
              context.req.path.startsWith("/api/notification")
                ? "read"
                : "write";
            context.set(
              "taskerAuthorization",
              await resolveProjectAccess(
                context.get("taskerAuthorization"),
                requiredAccess,
              ),
            );
          }
          await next();
        });
      },
    );
    if (nativeRoutes) protectedApi.route("/o", nativeRoutes);
    if (services.activity) {
      protectedApi.route("/activity", createActivityRoutes(services.activity));
    }
    if (services.column) {
      protectedApi.route("/column", createColumnRoutes(services.column));
    }
    if (services.externalLink) {
      protectedApi.route(
        "/external-link",
        createExternalLinkRoutes(services.externalLink),
      );
    }
    const disabledIntegration = async (
      context: Context<TaskerHonoEnvironment>,
    ) => {
      const authorization = context.get("taskerAuthorization");
      if (context.req.param("projectId") !== authorization.projectPublicId) {
        return context.json(
          { error: "Tasker session does not match the requested Lia project." },
          403,
        );
      }
      return context.json(null);
    };
    protectedApi.get(
      "/github-integration/project/:projectId",
      disabledIntegration,
    );
    protectedApi.get(
      "/gitea-integration/project/:projectId",
      disabledIntegration,
    );
    if (services.label) {
      protectedApi.route("/label", createLabelRoutes(services.label));
    }
    if (services.note) {
      protectedApi.route("/note", createNoteRoutes(services.note));
    }
    if (services.noteScene) {
      protectedApi.route("/note-scene", createNoteSceneRoutes(services.noteScene));
    }
    if (services.notification) {
      protectedApi.route(
        "/notification",
        createNotificationRoutes(services.notification),
      );
    }
    if (services.project) {
      protectedApi.route("/project", createProjectRoutes(services.project));
    }
    if (services.search) {
      protectedApi.route("/search", createTaskerSearchRoutes(services.search));
    }
    if (services.portability) {
      protectedApi.route("/task", createPortabilityRoutes(services.portability));
    }
    if (services.taskRelation) {
      protectedApi.route(
        "/task-relation",
        createTaskRelationRoutes(services.taskRelation),
      );
    }
    if (services.taskSettings) {
      protectedApi.route(
        "/task-settings",
        createTaskSettingsRoutes(services.taskSettings),
      );
    }
    if (services.task) {
      protectedApi.route("/task", createTaskRoutes(services.task));
    }
    app.route("/api", protectedApi);

    // Hosted MCP has moved to MCP Router (MR) and is no longer mounted directly in Tasker.
  }

  return app;
};
