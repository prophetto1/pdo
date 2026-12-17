import { randomBytes } from 'node:crypto';
import { existsSync, readFileSync } from 'node:fs';
import { createServer } from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { pdoApiUvEnvironmentPath } from './pdo-api-uv-env.mjs';
import { PDO_PORTS, localOtelHttpTracesUrl } from './pdo-dev-ports.mjs';
import {
  resolveOrdinaryDevDatabase,
  sanitizeDevChildEnv,
} from './pdo-dev-secret-source.mjs';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const apiRoot = path.join(repoRoot, 'services', 'api');
const DEFAULT_PORTS = Object.freeze({
  api: PDO_PORTS.api,
  mcpHttp: PDO_PORTS.mcpHttp,
  mcpSse: PDO_PORTS.mcpSse,
  web: PDO_PORTS.web,
});
const LAUNCH_MODES = new Set(['full', 'api-only', 'readonly-verify']);
const VERIFICATION_ENV_KEYS = new Set([
  'PDO_DEV_DATABASE_READONLY_VERIFY_FILE',
  'PDO_DEV_DATABASE_IDENTITY_VERIFY_FILE',
  'PDO_DEV_DATABASE_READONLY_VERIFY',
]);
const FOREIGN_DATABASE_ENV_KEYS = [
  'PGHOST', 'PGPORT', 'PGDATABASE', 'PGUSER', 'PGPASSWORD', 'PGSSLMODE',
  'PGCHANNELBINDING', 'PGOPTIONS', 'PGSSLROOTCERT', 'PGPASSFILE', 'PGSERVICE',
  'PGSERVICEFILE', 'SUPABASE_ACCESS_TOKEN', 'SUPABASE_SERVICE_ROLE_KEY',
  'PDO_TEST_DATABASE_URL', 'PDO_TEST_DATABASE_ADMIN_URL',
  'PDO_MIGRATION_DATABASE_URL', 'PDO_PROD_DATABASE_URL',
];
const READONLY_PATH_ENV_KEYS = [
  'PATH', 'TEMP', 'TMP', 'TMPDIR', 'HOME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH',
  'SYSTEMDRIVE', 'SYSTEMROOT', 'SystemRoot', 'WINDIR', 'COMSPEC', 'PATHEXT',
  'LOCALAPPDATA', 'APPDATA', 'ProgramData', 'ProgramFiles', 'ProgramFiles(x86)',
  'OS', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'PROCESSOR_IDENTIFIER',
  'USERNAME', 'USERDOMAIN', 'SESSIONNAME', 'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ',
];

export const PDO_DEV_MISSING_DATABASE_MESSAGE = 'PDO dev runtime requires Postgres identity storage. Start with `pnpm run dev` so the SOPS Supabase wrapper can provide PDO_DATABASE_URL, or set PDO_DATABASE_URL/PDO_DEV_DATABASE_URL before running `pnpm run dev:runtime`.';
export const PDO_DEV_READONLY_VERIFY_FILE_ENV = 'PDO_DEV_DATABASE_READONLY_VERIFY_FILE';
export const PDO_DEV_READONLY_VERIFY_COMMAND = 'uv run --no-sync --frozen python -m app.cli';
export const PDO_DEV_READONLY_VERIFY_ARGS = Object.freeze([
  'run', '--no-sync', '--frozen', 'python', '-m', 'app.cli',
]);
export const PDO_DEV_API_ARGS = Object.freeze(['run', 'python', '-m', 'app.cli']);
export const PDO_DEV_WEB_ARGS = Object.freeze(['--dir', 'apps/web', 'run', 'dev']);

const READONLY_FAILURE_CLASSES = new Set([
  'invalid_request', 'target_rejected', 'tls_rejected', 'database_unavailable',
  'read_only_guard_failed', 'identity_mismatch', 'query_failed',
  'readiness_failed', 'unexpected_failure',
]);
const READONLY_SUCCESS_RECEIPT_KEYS = [
  'ok', 'failure_class', 'client_ssl_in_use', 'current_user', 'session_user',
  'database', 'transaction_read_only', 'application_query', 'health',
];
const READONLY_HEALTH_KEYS = ['status', 'ok', 'service', 'database_ready', 'database_mode'];

function fail(code) {
  const error = new Error(code);
  error.code = code;
  throw error;
}

function validatePort(port) {
  if (!Number.isInteger(port) || port < 1 || port > 65535) fail('dev_port_configuration_invalid');
  return port;
}

function normalizeLaunchPorts(launchMode, ports) {
  if (launchMode === 'full') {
    const normalized = {
      api: validatePort(ports?.api ?? DEFAULT_PORTS.api),
      mcpHttp: validatePort(ports?.mcpHttp ?? DEFAULT_PORTS.mcpHttp),
      mcpSse: validatePort(ports?.mcpSse ?? DEFAULT_PORTS.mcpSse),
      web: validatePort(ports?.web ?? DEFAULT_PORTS.web),
    };
    const required = [normalized.web, normalized.api, normalized.mcpHttp, normalized.mcpSse];
    Object.defineProperty(normalized, 'requiredPorts', { value: required, enumerable: false });
    return { ports: normalized, required };
  }
  if (launchMode === 'api-only') {
    const normalized = {
      api: validatePort(ports?.api),
      mcpHttp: validatePort(ports?.mcpHttp),
      mcpSse: validatePort(ports?.mcpSse),
    };
    const required = [normalized.api, normalized.mcpHttp, normalized.mcpSse];
    Object.defineProperty(normalized, 'requiredPorts', { value: required, enumerable: false });
    return { ports: normalized, required };
  }
  return { ports: null, required: [] };
}

function assertPortFree(port) {
  return new Promise((resolve, reject) => {
    const server = createServer();
    let settled = false;
    const finish = (error) => {
      if (settled) return;
      settled = true;
      if (error) reject(error);
      else resolve();
    };
    server.once('error', () => finish(new Error(`dev_port_occupied:${port}`)));
    server.listen({ port, host: '127.0.0.1', exclusive: true }, () => {
      server.close(() => finish());
    });
  });
}

export async function assertPdoLaunchPortsFree(ports) {
  const values = Array.isArray(ports) ? ports : Object.values(ports ?? {});
  for (const raw of values) {
    const port = validatePort(raw);
    await assertPortFree(port);
  }
}

function removeVerificationEnv(childEnv) {
  for (const key of VERIFICATION_ENV_KEYS) delete childEnv[key];
}

function removeForeignDatabaseEnv(childEnv) {
  for (const key of FOREIGN_DATABASE_ENV_KEYS) delete childEnv[key];
  for (const key of Object.keys(childEnv)) {
    if (VERIFICATION_ENV_KEYS.has(key)) delete childEnv[key];
    else if (key.startsWith('INFISICAL_') || key.startsWith('PDO_DEV_INFISICAL_') || key.startsWith('SOPS_AGE_')) {
      delete childEnv[key];
    }
  }
}

function resolveVerificationReceiptFile(env, deps) {
  const candidate = deps.verificationReceiptFile ?? env[PDO_DEV_READONLY_VERIFY_FILE_ENV];
  if (typeof candidate !== 'string'
    || candidate === ''
    || candidate !== candidate.trim()
    || /[\u0000-\u001f\u007f]/.test(candidate)
    || !path.isAbsolute(candidate)) {
    fail('dev_readonly_verify_receipt_invalid');
  }
  const base = path.basename(candidate);
  if (base === '' || base === '.' || base === '..') fail('dev_readonly_verify_receipt_invalid');
  const exists = deps.existsSync ?? existsSync;
  if (exists(candidate)) fail('dev_readonly_verify_receipt_invalid');
  return candidate;
}

function buildReadonlyVerificationChildEnv(env, resolvedUrl, receiptFile) {
  const childEnv = {};
  for (const key of READONLY_PATH_ENV_KEYS) {
    if (Object.hasOwn(env, key) && env[key] !== undefined) childEnv[key] = env[key];
  }
  Object.assign(childEnv, {
    UV_PROJECT_ENVIRONMENT: pdoApiUvEnvironmentPath(),
    PDO_DATABASE_MODE: 'postgres',
    PDO_DATABASE_URL: resolvedUrl,
    [PDO_DEV_READONLY_VERIFY_FILE_ENV]: receiptFile,
    PYTHONDONTWRITEBYTECODE: '1',
    PYTHONUNBUFFERED: '1',
    PYTHONNOUSERSITE: '1',
    DO_NOT_TRACK: '1',
    LOGFIRE_ENABLED: 'false',
    OTEL_SDK_DISABLED: 'true',
    OTEL_TRACES_EXPORTER: 'none',
    OTEL_METRICS_EXPORTER: 'none',
    OTEL_LOGS_EXPORTER: 'none',
  });
  return childEnv;
}

function buildRegularChildEnv(env, resolved, launchMode, ports) {
  const childEnv = sanitizeDevChildEnv(env, resolved.mode);
  removeVerificationEnv(childEnv);
  if (resolved.mode !== 'env') removeForeignDatabaseEnv(childEnv);

  const tokenFromEnv = (env.PDO_SESSION_TOKEN ?? '').trim();
  const sessionToken = tokenFromEnv || randomBytes(32).toString('hex');
  const tokenSource = tokenFromEnv ? 'environment' : 'generated in-memory';
  const internalOpen = (env.PDO_INTERNAL_OPEN ?? '').trim() || '0';
  const uvEnvironment = (env.UV_PROJECT_ENVIRONMENT ?? '').trim() || pdoApiUvEnvironmentPath();
  Object.assign(childEnv, {
    UV_PROJECT_ENVIRONMENT: uvEnvironment,
    PDO_SESSION_TOKEN: sessionToken,
    PDO_INTERNAL_OPEN: internalOpen,
    PDO_DATABASE_MODE: 'postgres',
    PDO_DATABASE_URL: resolved.url,
    LOGFIRE_ENABLED:
      (env.LOGFIRE_ENABLED ?? '').trim() ||
      ((env.LOGFIRE_TOKEN ?? '').trim() ? 'true' : 'false'),
    OTEL_TRACES_EXPORTER: (env.OTEL_TRACES_EXPORTER ?? '').trim() || 'otlp',
    OTEL_EXPORTER_OTLP_ENDPOINT:
      (env.OTEL_EXPORTER_OTLP_ENDPOINT ?? '').trim() || localOtelHttpTracesUrl(),
    OTEL_SERVICE_NAME: (env.OTEL_SERVICE_NAME ?? '').trim() || 'pdo-api',
  });
  if (launchMode === 'api-only') {
    Object.assign(childEnv, {
      PDO_HOST: '127.0.0.1',
      PDO_PORT: String(ports.api),
      PDO_MCP_HTTP_PORT: String(ports.mcpHttp),
      PDO_MCP_SSE_PORT: String(ports.mcpSse),
    });
  }
  return { childEnv, tokenSource, internalOpen };
}

export async function preparePdoDevLaunch({ env = process.env, deps = {}, ports, launchMode = 'full' } = {}) {
  if (!LAUNCH_MODES.has(launchMode)) fail('dev_launch_mode_invalid');
  const sourceEnv = env && typeof env === 'object' ? env : {};
  const resolver = deps.resolveOrdinaryDevDatabase ?? resolveOrdinaryDevDatabase;
  const resolved = await resolver({ env: sourceEnv });
  if (!resolved || typeof resolved !== 'object') fail('dev_database_source_invalid');
  if (!['env', 'infisical', 'sops'].includes(resolved.mode)) fail('dev_database_source_invalid');
  if (typeof resolved.url !== 'string' || resolved.url.trim() === '') {
    throw new Error(PDO_DEV_MISSING_DATABASE_MESSAGE);
  }

  if (launchMode === 'readonly-verify') {
    const receiptFile = resolveVerificationReceiptFile(sourceEnv, deps);
    const childEnv = buildReadonlyVerificationChildEnv(sourceEnv, resolved.url, receiptFile);
    const safe = {
      launchMode,
      source: resolved.mode,
      ...(resolved.safe && typeof resolved.safe === 'object' ? resolved.safe : {}),
    };
    return { resolved, childEnv, ports: null, launchMode, safe };
  }

  const normalized = normalizeLaunchPorts(launchMode, ports);
  const { childEnv, tokenSource, internalOpen } = buildRegularChildEnv(
    sourceEnv,
    resolved,
    launchMode,
    normalized.ports,
  );
  const assertPorts = deps.assertPdoLaunchPortsFree ?? assertPdoLaunchPortsFree;
  await assertPorts(normalized.required);
  const safe = {
    launchMode,
    source: resolved.mode,
    ...(resolved.safe && typeof resolved.safe === 'object' ? resolved.safe : {}),
    token_source: tokenSource,
    has_token: true,
    database_mode: 'postgres',
    internal_open: internalOpen,
    ports: normalized.ports,
  };
  return {
    resolved,
    childEnv,
    ports: normalized.ports,
    launchMode,
    safe,
  };
}

export function pdoDevLaunchSpecs(prepared) {
  if (!prepared || !LAUNCH_MODES.has(prepared.launchMode)) fail('dev_launch_mode_invalid');
  return {
    api: {
      command: 'uv',
      args: [...PDO_DEV_API_ARGS],
      cwd: apiRoot,
      env: prepared.childEnv,
    },
    web: {
      command: 'pnpm',
      args: [...PDO_DEV_WEB_ARGS],
      cwd: repoRoot,
      env: prepared.childEnv,
    },
    readonlyVerify: {
      command: 'uv',
      args: [...PDO_DEV_READONLY_VERIFY_ARGS],
      cwd: apiRoot,
      env: prepared.childEnv,
    },
  };
}

export function validateReadonlyVerificationReceipt(payload) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    fail('dev_readonly_verify_receipt_invalid');
  }
  if (payload.ok !== true) {
    if (payload.ok === false
      && Object.keys(payload).length === 2
      && READONLY_FAILURE_CLASSES.has(payload.failure_class)) {
      const code = `dev_readonly_verify_failed:${payload.failure_class}`;
      const error = new Error(code);
      error.code = code;
      throw error;
    }
    fail('dev_readonly_verify_receipt_invalid');
  }
  const keys = Object.keys(payload);
  if (keys.length !== READONLY_SUCCESS_RECEIPT_KEYS.length
    || READONLY_SUCCESS_RECEIPT_KEYS.some(key => !Object.hasOwn(payload, key))) {
    fail('dev_readonly_verify_receipt_invalid');
  }
  const health = payload.health;
  if (payload.failure_class !== null
    || payload.client_ssl_in_use !== true
    || payload.current_user !== 'pdo_dev_app'
    || payload.session_user !== 'pdo_dev_app'
    || payload.database !== 'postgres'
    || payload.transaction_read_only !== 'on'
    || payload.application_query !== 'ok'
    || !health
    || typeof health !== 'object'
    || Array.isArray(health)
    || Object.keys(health).length !== READONLY_HEALTH_KEYS.length
    || READONLY_HEALTH_KEYS.some(key => !Object.hasOwn(health, key))
    || health.status !== 200
    || health.ok !== true
    || health.service !== 'pdo-api'
    || health.database_ready !== true
    || health.database_mode !== 'postgres') {
    fail('dev_readonly_verify_receipt_invalid');
  }
  return payload;
}

export function readReadonlyVerificationReceipt(receiptPath, deps = {}) {
  try {
    if (typeof receiptPath !== 'string' || receiptPath.trim() === '' || !path.isAbsolute(receiptPath)) {
      fail('dev_readonly_verify_receipt_invalid');
    }
    const reader = deps.readFileSync ?? readFileSync;
    const raw = reader(receiptPath);
    const text = Buffer.isBuffer(raw) ? raw.toString('utf8') : String(raw ?? '');
    return validateReadonlyVerificationReceipt(JSON.parse(text));
  } catch (error) {
    if (error?.message === 'dev_readonly_verify_receipt_invalid'
      || (typeof error?.code === 'string' && error.code.startsWith('dev_readonly_verify_failed:'))) {
      throw error;
    }
    fail('dev_readonly_verify_receipt_invalid');
  }
}

function defaultStopOwned(child) {
  if (!child || child.killed || typeof child.kill !== 'function') return;
  try {
    child.kill();
  } catch {
    // owned child cleanup only
  }
}

function scrubLaunchError(error, prepared) {
  let message = error instanceof Error ? error.message : String(error ?? 'dev_launch_failed');
  if (!message) message = 'dev_launch_failed';
  const url = prepared?.resolved?.url;
  if (typeof url === 'string' && url !== '') {
    message = message.split(url).join('[redacted-database-url]');
    try {
      const parsed = new URL(url);
      const encodedPassword = parsed.password;
      const decodedPassword = decodeURIComponent(encodedPassword);
      for (const password of [encodedPassword, decodedPassword]) {
        if (password) message = message.split(password).join('[redacted]');
      }
    } catch {
      // fixed error text remains scrubbed below
    }
  }
  const token = prepared?.childEnv?.PDO_SESSION_TOKEN;
  if (typeof token === 'string' && token !== '') {
    message = message.split(token).join('[redacted-session-token]');
  }
  const scrubbed = new Error(message);
  if (error && typeof error.code === 'string' && /^(dev_|vault_)/.test(error.code)) scrubbed.code = error.code;
  return scrubbed;
}

export async function dispatchPdoDevLaunch({ prepared, factories = {}, deps = {} } = {}) {
  if (!prepared || !LAUNCH_MODES.has(prepared.launchMode)) fail('dev_launch_mode_invalid');
  const stopOwned = deps.stopOwned ?? defaultStopOwned;
  const owned = new Set();
  const cleanup = () => {
    for (const child of [...owned]) {
      owned.delete(child);
      try {
        stopOwned(child);
      } catch {
        // preserve original failure while cleaning only owned children
      }
    }
  };
  try {
    if (prepared.launchMode === 'readonly-verify') {
      const startVerification = factories.startReadonlyVerification
        ?? factories.startVerification
        ?? factories.runReadonlyVerification;
      if (typeof startVerification !== 'function') fail('dev_launch_factory_invalid');
      const verification = await Promise.resolve(startVerification(prepared));
      if (verification && typeof verification === 'object') owned.add(verification);
      if (typeof factories.waitForReadonlyVerification === 'function') {
        await factories.waitForReadonlyVerification(verification, prepared);
      }
      if (verification && typeof verification === 'object') owned.delete(verification);
      return { verification };
    }

    if (typeof factories.startApi !== 'function' || typeof factories.waitForApiReady !== 'function') {
      fail('dev_launch_factory_invalid');
    }
    const api = await Promise.resolve(factories.startApi(prepared));
    if (api && typeof api === 'object') owned.add(api);
    await factories.waitForApiReady(api, prepared);
    if (prepared.launchMode === 'api-only') {
      if (api && typeof api === 'object') owned.delete(api);
      return { api };
    }
    if (typeof factories.startWeb !== 'function') fail('dev_launch_factory_invalid');
    const web = await Promise.resolve(factories.startWeb(prepared));
    if (web && typeof web === 'object') owned.add(web);
    owned.clear();
    return { api, web };
  } catch (error) {
    cleanup();
    throw scrubLaunchError(error, prepared);
  }
}
