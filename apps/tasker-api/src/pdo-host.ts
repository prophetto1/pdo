import type { Pool } from "pg";
import { z } from "zod";

import { LiaAuthorizationExchangeError } from "./lia-client.js";
import type { TaskerRuntimeConfig } from "./runtime-config.js";

const authorityContext = z.object({
  user_id: z.string().uuid(),
  organization_internal_id: z.string().uuid(),
  organization_public_id: z.string().min(1).max(80),
  project_internal_id: z.string().uuid(),
  project_public_id: z.string().min(1).max(80),
  membership_role: z.enum(["owner", "editor", "viewer"]),
  credential_id: z.string().uuid(),
});

export type PdoTaskerHost = {
  authorityOrigin: string;
  bridgeSecret: string;
  lane: string;
};

function origin(value: string | undefined, key: string): string {
  let parsed: URL;
  try {
    parsed = new URL(value ?? "");
  } catch {
    throw new Error(`${key} must be a valid origin.`);
  }
  const loopback = ["127.0.0.1", "localhost", "[::1]"].includes(parsed.hostname);
  if (value !== parsed.origin || (parsed.protocol !== "https:" && !(loopback && parsed.protocol === "http:"))) {
    throw new Error(`${key} must be an HTTPS origin or a loopback HTTP origin.`);
  }
  return parsed.origin;
}

export function readPdoTaskerConfig(env: NodeJS.ProcessEnv): TaskerRuntimeConfig {
  const databaseUrl = env.PDO_TASKER_DATABASE_URL;
  const bridgeSecret = env.PDO_TASKER_BRIDGE_SECRET;
  const lane = env.PDO_TASKER_LANE ?? "pdo-development";
  if (!databaseUrl || !bridgeSecret || bridgeSecret.length < 32) {
    throw new Error("PDO Tasker database and bridge credentials are required.");
  }
  const authorityOrigin = origin(env.PDO_TASKER_AUTHORITY_ORIGIN, "PDO_TASKER_AUTHORITY_ORIGIN");
  const webOrigin = origin(env.PDO_TASKER_WEB_ORIGIN, "PDO_TASKER_WEB_ORIGIN");
  const publicBaseUrl = origin(env.PDO_TASKER_PUBLIC_ORIGIN, "PDO_TASKER_PUBLIC_ORIGIN");
  const port = Number(env.PDO_TASKER_PORT ?? 8845);
  if (!Number.isInteger(port) || port < 1 || port > 65_535) {
    throw new Error("PDO_TASKER_PORT is out of bounds.");
  }
  return {
    databaseUrl,
    liaApiBaseUrl: authorityOrigin,
    allowedOrigins: [webOrigin],
    secureCookies: publicBaseUrl.startsWith("https:"),
    publicBaseUrl,
    port,
    hostname: env.PDO_TASKER_LISTEN_ALL === "1" ? "0.0.0.0" : "127.0.0.1",
    moveEnabled: env.PDO_TASKER_MOVE_ENABLED === "1",
    remindersEnabled: false,
    taskTelemetryMode: env.PDO_TASKER_TELEMETRY === "console" ? "console" : "none",
    pdoHost: { authorityOrigin, bridgeSecret, lane },
  };
}

function serviceRequest(host: PdoTaskerHost, path: string, body?: Record<string, string>) {
  return fetch(`${host.authorityOrigin}/api/tasker/${path}`, {
    method: body ? "POST" : "GET",
    headers: {
      Authorization: `Bearer ${host.bridgeSecret}`,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    redirect: "error",
    signal: AbortSignal.timeout(5000),
  });
}

export function createPdoAuthorizationCodeRedeemer(host: PdoTaskerHost) {
  return async (code: string) => {
    if (!/^pdotac_[A-Za-z0-9_-]{43}$/.test(code)) {
      throw new LiaAuthorizationExchangeError(401, "Tasker authorization code is invalid.");
    }
    let response: Response;
    try {
      response = await serviceRequest(host, "authorization-codes/redeem", { authorization_code: code });
    } catch {
      throw new LiaAuthorizationExchangeError(503, "PDO Tasker authority is unavailable.");
    }
    if (response.status === 401 || response.status === 404) {
      throw new LiaAuthorizationExchangeError(401, "Tasker authorization code is invalid or expired.");
    }
    if (!response.ok) {
      throw new LiaAuthorizationExchangeError(503, "PDO Tasker authority is unavailable.");
    }
    const parsed = authorityContext.safeParse(await response.json().catch(() => null));
    if (!parsed.success) throw new LiaAuthorizationExchangeError(503, "PDO Tasker authority returned an invalid response.");
    const value = parsed.data;
    return {
      userId: value.user_id,
      credentialId: value.credential_id,
      organizationPublicId: value.organization_public_id,
      organizationInternalId: value.organization_internal_id,
      projectPublicId: value.project_public_id,
      projectInternalId: value.project_internal_id,
      membershipRole: value.membership_role,
    };
  };
}

export async function isPdoTaskerReady(pool: Pool, host: PdoTaskerHost) {
  const [database, authority] = await Promise.all([
    pool.query<{ ready: boolean }>(`
      SELECT
        (SELECT max(created_at) FROM tasker.__drizzle_migrations) = 1797120000000
        AND NOT has_schema_privilege(current_user, 'tasker', 'CREATE')
        AND NOT has_table_privilege(current_user, 'public.auth_sessions', 'SELECT')
        AND has_table_privilege(current_user, 'tasker.task', 'SELECT')
        AND has_table_privilege(current_user, 'tasker.task', 'INSERT')
        AND has_table_privilege(current_user, 'tasker.task', 'UPDATE')
        AND has_table_privilege(current_user, 'tasker.task', 'DELETE')
        AND has_function_privilege(current_user, 'tasker_authority.check_credential_v1(uuid,text,uuid)', 'EXECUTE')
        AND has_function_privilege(current_user, 'tasker_authority.resolve_project_access_v1(uuid,uuid,text,uuid,text,text,boolean)', 'EXECUTE')
        AND has_function_privilege(current_user, 'tasker_authority.resolve_assignee_v1(uuid,uuid,uuid)', 'EXECUTE')
        AND has_function_privilege(current_user, 'tasker_authority.resolve_notification_recipients_v1(uuid,uuid,uuid[])', 'EXECUTE')
        AS ready
    `),
    serviceRequest(host, "authority/ready"),
  ]);
  return authority.ok && database.rows[0]?.ready === true;
}
