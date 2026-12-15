import { createHash, randomBytes, randomUUID } from "node:crypto";

import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { WebStandardStreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/webStandardStreamableHttp.js";
import { Hono } from "hono";

import type {
  TaskerAuthorizationContext,
  TaskerSessionStore,
} from "../app.js";
import {
  LiaAuthorizationExchangeError,
  type LiaApiKeyContextResolver,
} from "../lia-client.js";
import type {
  TaskerHonoEnvironment,
  TaskerSessionReader,
} from "../session-auth.js";
import {
  oauthAuthorizationServerMetadata,
  oauthProtectedResourceMetadata,
} from "./oauth-metadata.js";
import {
  createHostedReadOnlyMcpServer,
  type HostedMcpReadServices,
} from "./read-only-server.js";

const AGENT_SESSION_TTL_SECONDS = 12 * 60 * 60;

export type CreateHostedMcpRoutesOptions = {
  publicBaseUrl: string;
  sessionStore: TaskerSessionStore;
  sessionReader: TaskerSessionReader;
  resolveApiKeyContext?: LiaApiKeyContextResolver;
  services: HostedMcpReadServices;
  now?: () => Date;
  generateSessionToken?: () => string;
};

const hashSessionToken = (token: string) =>
  createHash("sha256").update(token, "utf8").digest("hex");

const createSessionToken = () =>
  `liats_${randomBytes(32).toString("base64url")}`;

const sessions = new Map<string, WebStandardStreamableHTTPServerTransport>();

type DynamicClient = {
  clientId: string;
  redirectUris: string[];
  clientName?: string;
  issuedAt: number;
};

const dynamicClients = new Map<string, DynamicClient>();

function isAllowedLoopbackRedirectUri(value: string): boolean {
  if (value.length > 2_048) return false;
  try {
    const url = new URL(value);
    return (
      url.protocol === "http:" &&
      (url.hostname === "127.0.0.1" || url.hostname === "[::1]") &&
      !url.username &&
      !url.password &&
      !url.hash
    );
  } catch {
    return false;
  }
}

function resolvePublicBase(
  request: Request,
  configuredBase: string,
): string {
  const configured = configuredBase.trim().replace(/\/+$/, "");
  if (configured) return configured;
  const url = new URL(request.url);
  return `${url.protocol}//${url.host}`;
}

function bearerToken(request: Request): string | null {
  const authorization = request.headers.get("authorization")?.trim() ?? "";
  const match = /^Bearer\s+(\S+)$/i.exec(authorization);
  return match?.[1]?.trim() || null;
}

async function resolveAuthorizationFromRequest(
  request: Request,
  {
    sessionReader,
    resolveApiKeyContext,
    now,
  }: {
    sessionReader: TaskerSessionReader;
    resolveApiKeyContext?: LiaApiKeyContextResolver;
    now: () => Date;
  },
): Promise<TaskerAuthorizationContext | null> {
  const token = bearerToken(request);
  if (!token) return null;

  const organizationPublicId =
    request.headers.get("x-lia-organization-public-id")?.trim() ?? "";
  const projectPublicId =
    request.headers.get("x-lia-project-public-id")?.trim() ?? "";

  if (token.startsWith("liak_")) {
    if (!resolveApiKeyContext || !organizationPublicId || !projectPublicId) {
      return null;
    }
    try {
      return await resolveApiKeyContext(
        token,
        organizationPublicId,
        projectPublicId,
      );
    } catch (error) {
      if (error instanceof LiaAuthorizationExchangeError) return null;
      throw error;
    }
  }

  if (!token.startsWith("liats_")) return null;
  const session = await sessionReader.findActiveByTokenHash(
    hashSessionToken(token),
    now(),
  );
  if (!session || session.expiresAt.getTime() <= now().getTime()) return null;
  if (
    organizationPublicId &&
    organizationPublicId !== session.organizationPublicId
  ) {
    return null;
  }
  if (projectPublicId && projectPublicId !== session.projectPublicId) {
    return null;
  }
  return {
    userId: session.userId,
    organizationPublicId: session.organizationPublicId,
    organizationInternalId: session.organizationInternalId,
    projectPublicId: session.projectPublicId,
    projectInternalId: session.projectInternalId,
    membershipRole: session.membershipRole,
  };
}

export function createHostedMcpRoutes({
  publicBaseUrl,
  sessionStore,
  sessionReader,
  resolveApiKeyContext,
  services,
  now = () => new Date(),
  generateSessionToken = createSessionToken,
}: CreateHostedMcpRoutesOptions) {
  const routes = new Hono<TaskerHonoEnvironment>();

  const metadataFromRequest = (request: Request) => {
    const base = resolvePublicBase(request, publicBaseUrl);
    return {
      as: oauthAuthorizationServerMetadata({ publicBaseUrl: base }),
      prm: oauthProtectedResourceMetadata({ publicBaseUrl: base }),
      base,
    };
  };

  const serveAuthorizationServerMetadata = (request: Request) => {
    const { as } = metadataFromRequest(request);
    return Response.json(as);
  };

  const serveProtectedResourceMetadata = (request: Request) => {
    const { prm } = metadataFromRequest(request);
    return Response.json(prm);
  };

  // Root discovery (CLOSEOUT probes these paths).
  routes.get("/.well-known/oauth-authorization-server", (c) =>
    serveAuthorizationServerMetadata(c.req.raw),
  );
  routes.get("/.well-known/oauth-protected-resource", (c) =>
    serveProtectedResourceMetadata(c.req.raw),
  );
  // Nested discovery shapes used by some MCP clients / donor compatibility.
  routes.get("/.well-known/oauth-authorization-server/api", (c) =>
    serveAuthorizationServerMetadata(c.req.raw),
  );
  routes.get("/.well-known/oauth-protected-resource/mcp", (c) =>
    serveProtectedResourceMetadata(c.req.raw),
  );
  routes.get("/api/.well-known/oauth-authorization-server", (c) =>
    serveAuthorizationServerMetadata(c.req.raw),
  );
  routes.get("/api/.well-known/oauth-protected-resource", (c) =>
    serveProtectedResourceMetadata(c.req.raw),
  );
  routes.get("/api/.well-known/oauth-protected-resource/api/mcp", (c) =>
    serveProtectedResourceMetadata(c.req.raw),
  );
  routes.get("/api/.well-known/oauth-authorization-server/api", (c) =>
    serveAuthorizationServerMetadata(c.req.raw),
  );

  routes.post("/api/mcp/register", async (c) => {
    const body = (await c.req.json().catch(() => null)) as {
      client_name?: unknown;
      redirect_uris?: unknown;
      grant_types?: unknown;
      response_types?: unknown;
      token_endpoint_auth_method?: unknown;
    } | null;
    const redirectUris = body?.redirect_uris;
    if (
      !Array.isArray(redirectUris) ||
      redirectUris.length === 0 ||
      redirectUris.length > 10 ||
      !redirectUris.every(
        (redirectUri): redirectUri is string =>
          typeof redirectUri === "string" &&
          isAllowedLoopbackRedirectUri(redirectUri),
      )
    ) {
      return c.json({ error: "invalid_redirect_uri" }, 400);
    }
    const clientId = randomUUID();
    const issuedAt = Math.floor(now().getTime() / 1000);
    const clientName =
      typeof body?.client_name === "string"
        ? body.client_name.slice(0, 200)
        : undefined;
    dynamicClients.set(clientId, {
      clientId,
      redirectUris,
      clientName,
      issuedAt,
    });
    return c.json({
      client_id: clientId,
      client_id_issued_at: issuedAt,
      redirect_uris: redirectUris,
      client_name: clientName,
      token_endpoint_auth_method:
        body?.token_endpoint_auth_method ?? "none",
      grant_types: body?.grant_types ?? [
        "client_credentials",
        "urn:ietf:params:oauth:grant-type:token-exchange",
      ],
      response_types: body?.response_types ?? ["code"],
    });
  });

  /**
   * Browser authorize is not a second IdP. Lia issues `liak_` keys in product
   * settings; this endpoint explains the contract and returns 501 for code flow
   * until a dedicated consent UI is productized. Token endpoint supports
   * client_credentials / token-exchange with an existing Lia bearer.
   */
  routes.get("/api/mcp/authorize", (c) => {
    const { base } = metadataFromRequest(c.req.raw);
    return c.json(
      {
        error: "authorization_pending_product_ui",
        error_description:
          "Lia Tasker hosted MCP authenticates with Lia user API keys (liak_) or agent sessions (liats_). Create a key in Lia User Settings, then POST /api/mcp/token with grant_type=client_credentials and Authorization: Bearer liak_… plus org/project headers. Full browser authorization_code UI is not the Lia IdP path.",
        token_endpoint: `${base}/api/mcp/token`,
        documentation: oauthAuthorizationServerMetadata({
          publicBaseUrl: base,
        }).service_documentation,
      },
      501,
    );
  });

  routes.post("/api/mcp/token", async (c) => {
    const contentType = c.req.header("content-type") ?? "";
    let grantType = "";
    if (contentType.includes("application/x-www-form-urlencoded")) {
      const form = await c.req.parseBody();
      grantType = String(form.grant_type ?? "");
    } else {
      const body = (await c.req.json().catch(() => null)) as {
        grant_type?: string;
      } | null;
      grantType = body?.grant_type ?? "";
    }

    if (
      grantType !== "client_credentials" &&
      grantType !== "urn:ietf:params:oauth:grant-type:token-exchange"
    ) {
      return c.json(
        {
          error: "unsupported_grant_type",
          error_description:
            "Use client_credentials or token-exchange with a Lia liak_ bearer (and org/project headers).",
        },
        400,
      );
    }

    const rawBearer = bearerToken(c.req.raw);
    if (!rawBearer?.startsWith("liak_")) {
      return c.json(
        {
          error: "invalid_client",
          error_description:
            "Authorization: Bearer liak_… is required for token mint.",
        },
        401,
      );
    }

    const organizationPublicId =
      c.req.header("x-lia-organization-public-id")?.trim() ?? "";
    const projectPublicId =
      c.req.header("x-lia-project-public-id")?.trim() ?? "";
    if (!resolveApiKeyContext || !organizationPublicId || !projectPublicId) {
      return c.json(
        {
          error: "invalid_request",
          error_description:
            "X-Lia-Organization-Public-Id and X-Lia-Project-Public-Id are required.",
        },
        400,
      );
    }

    let authorization: TaskerAuthorizationContext;
    try {
      authorization = await resolveApiKeyContext(
        rawBearer,
        organizationPublicId,
        projectPublicId,
      );
    } catch (error) {
      if (error instanceof LiaAuthorizationExchangeError) {
        return c.json({ error: "invalid_client", error_description: error.message }, error.status as 401);
      }
      throw error;
    }

    const rawSessionToken = generateSessionToken();
    const issuedAt = now();
    const expiresAt = new Date(
      issuedAt.getTime() + AGENT_SESSION_TTL_SECONDS * 1000,
    );
    await sessionStore.create({
      sessionTokenHash: hashSessionToken(rawSessionToken),
      ...authorization,
      expiresAt,
    });

    return c.json({
      access_token: rawSessionToken,
      token_type: "Bearer",
      expires_in: AGENT_SESSION_TTL_SECONDS,
      scope: "tasker:read",
    });
  });

  const handleMcp = async (request: Request): Promise<Response> => {
    const { base } = metadataFromRequest(request);

    const method = request.method.toUpperCase();
    const allowMethods = "GET, POST, DELETE";
    if (method === "OPTIONS") {
      return new Response(null, {
        status: 204,
        headers: {
          Allow: allowMethods,
        },
      });
    }

    if (method !== "GET" && method !== "POST" && method !== "DELETE") {
      return Response.json(
        {
          error: "method_not_allowed",
          error_description: "Allowed methods: GET, POST, DELETE.",
        },
        {
          status: 405,
          headers: {
            Allow: allowMethods,
            "content-type": "application/json; charset=UTF-8",
          },
        },
      );
    }

    const authorization = await resolveAuthorizationFromRequest(request, {
      sessionReader,
      resolveApiKeyContext,
      now,
    });
    if (!authorization) {
      const prmUrl = `${base}/.well-known/oauth-protected-resource`;
      return Response.json(
        {
          error: "invalid_token",
          error_description:
            "Missing or invalid Bearer token. Use liak_ (with org/project headers) or liats_ from /api/mcp/token.",
        },
        {
          status: 401,
          headers: {
            "WWW-Authenticate": `Bearer resource_metadata="${prmUrl}"`,
            "content-type": "application/json; charset=UTF-8",
          },
        },
      );
    }

    const sessionId = request.headers.get("mcp-session-id");
    if (sessionId) {
      const existing = sessions.get(sessionId);
      if (!existing) {
        return Response.json(
          { error: "Session not found" },
          {
            status: 404,
            headers: { "content-type": "application/json; charset=UTF-8" },
          },
        );
      }

      return existing.handleRequest(request);
    }

    if (method === "DELETE") {
      return Response.json(
        {
          error: "missing_session_id",
          error_description: "DELETE requires mcp-session-id.",
        },
        { status: 400 },
      );
    }

    if (method === "GET") {
      return Response.json(
        {
          error: "method_not_allowed",
          error_description:
            "GET without mcp-session-id is not supported on this MCP endpoint.",
        },
        {
          status: 405,
          headers: {
            Allow: allowMethods,
            "content-type": "application/json; charset=UTF-8",
          },
        },
      );
    }

    if (method !== "POST") {
      return Response.json(
        {
          error: "method_not_allowed",
          error_description:
            "Initialize MCP with POST. Authenticated Bearer required.",
        },
        {
          status: 405,
          headers: {
            Allow: allowMethods,
            "content-type": "application/json; charset=UTF-8",
          },
        },
      );
    }

    const transport = new WebStandardStreamableHTTPServerTransport({
      sessionIdGenerator: () => randomUUID(),
    });
    transport.onclose = () => {
      if (transport.sessionId) sessions.delete(transport.sessionId);
    };

    const server: McpServer = createHostedReadOnlyMcpServer(
      authorization,
      services,
    );
    await server.connect(transport);
    const response = await transport.handleRequest(request);
    if (transport.sessionId) {
      sessions.set(transport.sessionId, transport);
    }
    return response;
  };

  routes.all("/mcp", (c) => handleMcp(c.req.raw));
  routes.all("/api/mcp", (c) => handleMcp(c.req.raw));

  return routes;
}
