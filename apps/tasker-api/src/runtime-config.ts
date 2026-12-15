import { isIP } from "node:net";
import { isAbsolute } from "node:path";
import type { PdoTaskerHost } from "./pdo-host.js";

export interface LiaTaskPrivateConfig {
  port: number;
  bindAddress?: string;
  lane: string;
  serverName: string;
  keyPath: string;
  certificatePath: string;
  verifierPath: string;
}

export interface TaskerRuntimeConfig {
  databaseUrl: string;
  liaApiBaseUrl: string;
  allowedOrigins: string[];
  secureCookies: boolean;
  port: number;
  hostname?: "0.0.0.0" | "127.0.0.1";
  /** Public Tasker base URL for OAuth discovery (optional; request host fallback). */
  publicBaseUrl: string;
  moveEnabled: boolean;
  remindersEnabled: boolean;
  privateTasks?: LiaTaskPrivateConfig;
  taskTelemetryMode?: "none" | "console";
  pdoHost?: PdoTaskerHost;
}

const required = (
  environment: NodeJS.ProcessEnv,
  key:
    | "LIA_TASKER_DATABASE_URL"
    | "LIA_TASKER_MIGRATION_DATABASE_URL"
    | "LIA_API_BASE_URL",
): string => {
  const value = environment[key]?.trim();
  if (!value) throw new Error(`${key} is required.`);
  return value;
};

const readPort = (rawPort: string | undefined): number => {
  const port = rawPort === undefined ? 1722 : Number(rawPort);
  if (!Number.isInteger(port) || port < 1 || port > 65_535) {
    throw new Error("PORT must be an integer between 1 and 65535.");
  }
  return port;
};

const readHost = (rawHost: string | undefined): "0.0.0.0" | "127.0.0.1" => {
  if (rawHost === undefined || rawHost === "0.0.0.0") return "0.0.0.0";
  if (rawHost === "127.0.0.1") return "127.0.0.1";
  throw new Error("LIA_TASKER_HOST must be 0.0.0.0 or 127.0.0.1.");
};

const readSecureCookies = (rawValue: string | undefined): boolean => {
  if (rawValue === undefined || rawValue === "true") return true;
  if (rawValue === "false") return false;
  throw new Error("LIA_TASKER_SECURE_COOKIES must be true or false.");
};

const readDisabledByDefaultFlag = (
  rawValue: string | undefined,
  key: string,
): boolean => {
  if (rawValue === undefined || rawValue === "false") return false;
  if (rawValue === "true") return true;
  throw new Error(`${key} must be true or false.`);
};

const readAllowedOrigins = (rawValue: string | undefined): string[] => {
  const origins = [
    ...new Set(
      (rawValue ?? "")
        .split(",")
        .map((origin) => origin.trim())
        .filter(Boolean),
    ),
  ];
  if (origins.length === 0) {
    throw new Error("LIA_TASKER_ALLOWED_ORIGINS requires at least one origin.");
  }
  for (const origin of origins) {
    let parsed: URL;
    try {
      parsed = new URL(origin);
    } catch {
      throw new Error(`Invalid Tasker allowed origin: ${origin}`);
    }
    if (
      (parsed.protocol !== "https:" && parsed.protocol !== "http:") ||
      parsed.origin !== origin
    ) {
      throw new Error(`Invalid Tasker allowed origin: ${origin}`);
    }
  }
  return origins;
};

export const readTaskerDatabaseUrl = (
  environment: NodeJS.ProcessEnv = process.env,
): string => required(environment, "LIA_TASKER_DATABASE_URL");

export const readTaskerMigrationDatabaseUrl = (
  environment: NodeJS.ProcessEnv = process.env,
): string => required(environment, "LIA_TASKER_MIGRATION_DATABASE_URL");

function readPrivateTasks(environment: NodeJS.ProcessEnv): {
  privateTasks?: LiaTaskPrivateConfig;
} {
  const keys = [
    "PORT",
    "BIND",
    "LANE",
    "SERVER_NAME",
    "KEY_PATH",
    "CERTIFICATE_PATH",
    "VERIFIER_PATH",
  ] as const;
  const enabled = environment.LIA_TASK_DOMAIN_ENABLED;
  if (enabled === undefined || enabled === "false") {
    if (keys.some((key) => environment[`LIA_TASK_DOMAIN_${key}`] !== undefined))
      throw new Error(
        "Disabled private task listener has partial configuration",
      );
    return {};
  }
  if (enabled !== "true")
    throw new Error("LIA_TASK_DOMAIN_ENABLED must be true or false");
  const read = (key: (typeof keys)[number]) => {
    const value = environment[`LIA_TASK_DOMAIN_${key}`];
    if (!value || value !== value.trim() || /[\r\n\0]/.test(value))
      throw new Error("Incomplete private task listener configuration");
    return value;
  };
  const portText = read("PORT");
  const port = Number(portText);
  const lane = read("LANE");
  const serverName = read("SERVER_NAME");
  const keyPath = read("KEY_PATH");
  const certificatePath = read("CERTIFICATE_PATH");
  const verifierPath = read("VERIFIER_PATH");
  const bind = environment.LIA_TASK_DOMAIN_BIND;
  const flyAddress = environment.FLY_PRIVATE_IP;
  let bindAddress: string | undefined;
  if (bind !== undefined) {
    if (bind !== "fly-6pn" || !flyAddress || isIP(flyAddress) !== 6 || !/^fdaa:/i.test(flyAddress))
      throw new Error("Invalid private task listener binding");
    bindAddress = flyAddress;
  }
  if (
    !/^[1-9][0-9]*$/.test(portText) ||
    port > 65_535 ||
    port === readPort(environment.PORT) ||
    !/^[a-z0-9][a-z0-9-]{0,62}$/.test(lane) ||
    isIP(serverName) ||
    serverName.length > 253 ||
    !serverName
      .split(".")
      .every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label)) ||
    ![keyPath, certificatePath, verifierPath].every(isAbsolute) ||
    new Set([keyPath, certificatePath, verifierPath]).size !== 3
  )
    throw new Error("Invalid private task listener configuration");
  return {
    privateTasks: {
      port,
      bindAddress,
      lane,
      serverName,
      keyPath,
      certificatePath,
      verifierPath,
    },
  };
}

export const readTaskerRuntimeConfig = (
  environment: NodeJS.ProcessEnv = process.env,
): TaskerRuntimeConfig => ({
  databaseUrl: readTaskerDatabaseUrl(environment),
  liaApiBaseUrl: required(environment, "LIA_API_BASE_URL").replace(/\/+$/, ""),
  allowedOrigins: readAllowedOrigins(environment.LIA_TASKER_ALLOWED_ORIGINS),
  secureCookies: readSecureCookies(environment.LIA_TASKER_SECURE_COOKIES),
  port: readPort(environment.PORT),
  hostname: readHost(environment.LIA_TASKER_HOST),
  publicBaseUrl: (
    environment.LIA_TASKER_PUBLIC_URL ??
    environment.LIA_TASKER_API_URL ??
    ""
  )
    .trim()
    .replace(/\/+$/, ""),
  moveEnabled: readDisabledByDefaultFlag(
    environment.LIA_TASKER_MOVE_ENABLED,
    "LIA_TASKER_MOVE_ENABLED",
  ),
  remindersEnabled: readDisabledByDefaultFlag(
    environment.LIA_TASKER_REMINDERS_ENABLED,
    "LIA_TASKER_REMINDERS_ENABLED",
  ),
  ...readPrivateTasks(environment),
  ...readTaskTelemetry(environment),
});

function readTaskTelemetry(environment: NodeJS.ProcessEnv): { taskTelemetryMode?: "console" } {
  const mode = environment.LIA_TASK_TELEMETRY_MODE;
  if (mode === undefined || mode === "none") return {};
  if (mode !== "console" || environment.LIA_TASK_DOMAIN_ENABLED !== "true")
    throw new Error("Invalid native task telemetry configuration");
  return { taskTelemetryMode: "console" };
}
