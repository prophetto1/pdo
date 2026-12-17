import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  PdoDevVaultFailure,
  PDO_DEV_VAULT_CA_PATH,
  PDO_DEV_VAULT_ORIGIN,
  assertPdoDevVaultTransport,
  readPdoDevDatabaseUrl,
} from './pdo-dev-infisical.mjs';
import {
  derivePdoDevVerifyFullUrl,
  parsePdoDevDirectUrl,
} from './pdo-dev-database-target.mjs';

export const PDO_DEV_DATABASE_SOURCE_ENV = 'PDO_DEV_DATABASE_SOURCE';

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const SOPS_SECRETS_PATH = path.join(REPO_ROOT, 'secrets', 'dev', 'pdo-supabase.yaml');
const DEFAULT_BOOTSTRAP_PATH = path.join(
  process.env.LOCALAPPDATA ?? '',
  'PDO',
  'infisical-dev',
  'runtime-bootstrap.sops.yaml',
);
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const BOOTSTRAP_FIELDS = {
  siteUrl: 'PDO_DEV_INFISICAL_SITE_URL',
  caPath: 'PDO_DEV_INFISICAL_CA_PATH',
  projectId: 'PDO_DEV_INFISICAL_PROJECT_ID',
  clientId: 'PDO_DEV_INFISICAL_CLIENT_ID',
  clientSecret: 'PDO_DEV_INFISICAL_CLIENT_SECRET',
  secretPath: 'PDO_DEV_INFISICAL_SECRET_PATH',
  loopbackForward: 'PDO_DEV_INFISICAL_LOOPBACK_FORWARD',
};
const REQUIRED_BOOTSTRAP_KEYS = new Set([
  BOOTSTRAP_FIELDS.siteUrl,
  BOOTSTRAP_FIELDS.caPath,
  BOOTSTRAP_FIELDS.projectId,
  BOOTSTRAP_FIELDS.clientId,
  BOOTSTRAP_FIELDS.clientSecret,
  BOOTSTRAP_FIELDS.secretPath,
]);
const ALLOWED_BOOTSTRAP_KEYS = new Set([...REQUIRED_BOOTSTRAP_KEYS, BOOTSTRAP_FIELDS.loopbackForward]);
const STRIP_EXACT = new Set([
  'INFISICAL_TOKEN',
  'PDO_DEV_DATABASE_SOURCE',
  'PDO_DEV_DATABASE_URL',
  'PDO_DATABASE_URL',
  'PDO_PROD_DATABASE_URL',
  'PDO_TEST_DATABASE_ADMIN_URL',
  'SUPABASE_ACCESS_TOKEN',
  'PDO_MIGRATION_DATABASE_URL',
  'PGSSLROOTCERT',
  'PGPASSFILE',
  'PGSERVICE',
  'PGSERVICEFILE',
]);
const STRIP_PREFIXES = ['INFISICAL_', 'PDO_DEV_INFISICAL_', 'SOPS_AGE_'];

function fail(code) {
  const error = new Error(code);
  error.code = code;
  throw error;
}

function pathKey(value) {
  const resolved = path.resolve(value);
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
}

export function legacyDatabaseUrl(env = process.env) {
  return (env.PDO_DATABASE_URL ?? env.PDO_DEV_DATABASE_URL ?? '').trim();
}

function hasAmbientDatabaseUrl(env) {
  for (const key of ['PDO_DATABASE_URL', 'PDO_DEV_DATABASE_URL']) {
    const value = env[key];
    if (typeof value === 'string' ? value.trim() !== '' : value !== undefined && value !== null && String(value).trim() !== '') {
      return true;
    }
  }
  return false;
}

function bootstrapPathFor(env) {
  const override = env.PDO_DEV_INFISICAL_BOOTSTRAP_FILE;
  if (override !== undefined && override !== '') {
    if (typeof override !== 'string' || !path.isAbsolute(override)) {
      fail('dev_database_bootstrap_invalid');
    }
    return override;
  }
  return DEFAULT_BOOTSTRAP_PATH;
}

function validateBootstrap(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) fail('dev_database_bootstrap_invalid');
  for (const key of Object.keys(value)) {
    if (!ALLOWED_BOOTSTRAP_KEYS.has(key)) fail('dev_database_bootstrap_invalid');
  }
  for (const key of REQUIRED_BOOTSTRAP_KEYS) {
    if (!Object.hasOwn(value, key) || typeof value[key] !== 'string' || value[key].trim() === '') {
      fail('dev_database_bootstrap_invalid');
    }
  }
  if (value[BOOTSTRAP_FIELDS.siteUrl] !== PDO_DEV_VAULT_ORIGIN) fail('dev_database_bootstrap_invalid');
  const caPath = value[BOOTSTRAP_FIELDS.caPath];
  if (!path.isAbsolute(caPath) || pathKey(caPath) !== pathKey(PDO_DEV_VAULT_CA_PATH)) {
    fail('dev_database_bootstrap_invalid');
  }
  if (!UUID_PATTERN.test(value[BOOTSTRAP_FIELDS.projectId])) fail('dev_database_bootstrap_invalid');
  if (!value[BOOTSTRAP_FIELDS.secretPath].startsWith('/')) fail('dev_database_bootstrap_invalid');
  let loopbackForward = true;
  if (Object.hasOwn(value, BOOTSTRAP_FIELDS.loopbackForward)) {
    loopbackForward = value[BOOTSTRAP_FIELDS.loopbackForward];
    if (typeof loopbackForward !== 'boolean') fail('dev_database_bootstrap_invalid');
  }
  return {
    siteUrl: value[BOOTSTRAP_FIELDS.siteUrl],
    caPath,
    projectId: value[BOOTSTRAP_FIELDS.projectId],
    clientId: value[BOOTSTRAP_FIELDS.clientId],
    clientSecret: value[BOOTSTRAP_FIELDS.clientSecret],
    secretPath: value[BOOTSTRAP_FIELDS.secretPath],
    loopbackForward,
  };
}

function defaultReadBootstrap(bootstrapPath) {
  let result;
  try {
    result = spawnSync('sops', ['decrypt', '--output-type', 'json', bootstrapPath], {
      cwd: REPO_ROOT,
      windowsHide: true,
      encoding: 'utf8',
      maxBuffer: 1024 * 1024,
      timeout: 15000,
    });
  } catch {
    fail('dev_database_bootstrap_invalid');
  }
  if (!result || result.error || result.status !== 0 || typeof result.stdout !== 'string' || result.stdout.trim() === '') {
    fail('dev_database_bootstrap_invalid');
  }
  let parsed;
  try {
    parsed = JSON.parse(result.stdout);
  } catch {
    fail('dev_database_bootstrap_invalid');
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) fail('dev_database_bootstrap_invalid');
  return parsed;
}

export function decodeSopsExtractedScalar(output) {
  if (typeof output !== 'string') fail('dev_database_sops_failed');
  const text = output.replace(/\r?\n$/, '');
  if (text === ''
    || text.trim() === ''
    || text.includes('\n')
    || text.includes('\r')
    || /[\u0000-\u001f\u007f]/.test(text)) {
    fail('dev_database_sops_failed');
  }
  if (text.startsWith('"')) {
    let parsed;
    try {
      parsed = JSON.parse(text);
    } catch {
      fail('dev_database_sops_failed');
    }
    if (typeof parsed !== 'string'
      || parsed === ''
      || /[\u0000-\u001f\u007f\r\n]/.test(parsed)) {
      fail('dev_database_sops_failed');
    }
    return parsed;
  }
  if (text.startsWith('{') || text.startsWith('[')) fail('dev_database_sops_failed');
  return text;
}

export function defaultDecryptSopsField(deps = {}) {
  let result;
  try {
    const run = deps.spawnSync ?? spawnSync;
    result = run('sops', [
      'decrypt',
      '--output-type',
      'json',
      '--extract',
      '["PDO_DEV_DATABASE_URL"]',
      SOPS_SECRETS_PATH,
    ], {
      cwd: REPO_ROOT,
      windowsHide: true,
      encoding: 'utf8',
      maxBuffer: 1024 * 1024,
      timeout: 15000,
    });
  } catch {
    fail('dev_database_sops_failed');
  }
  if (!result || result.error || result.status !== 0 || typeof result.stdout !== 'string') {
    fail('dev_database_sops_failed');
  }
  return decodeSopsExtractedScalar(result.stdout);
}

function mapVaultFailure(error) {
  if (error instanceof PdoDevVaultFailure
    || error?.name === 'PdoDevVaultFailure'
    || (typeof error?.code === 'string' && error.code.startsWith('vault_'))) {
    return new PdoDevVaultFailure(error.code);
  }
  return null;
}

function parseAndDerive(directUrl, deps, failureCode) {
  if (typeof directUrl !== 'string' || directUrl.trim() === '') fail(failureCode);
  const parse = deps.parseDirectUrl ?? parsePdoDevDirectUrl;
  const derive = deps.deriveVerifyFullUrl ?? derivePdoDevVerifyFullUrl;
  const parsed = parse(directUrl);
  const derived = derive(parsed);
  if (!derived || typeof derived !== 'object' || typeof derived.url !== 'string' || derived.url.trim() === '') {
    fail(failureCode);
  }
  return { url: derived.url, safe: derived.safe };
}

async function resolveInfisical(env, deps) {
  try {
    const bootstrapPath = bootstrapPathFor(env);
    const readBootstrap = deps.readBootstrap ?? defaultReadBootstrap;
    const bootstrap = validateBootstrap(await readBootstrap(bootstrapPath));
    const transportConfig = {
      siteUrl: bootstrap.siteUrl,
      caPath: bootstrap.caPath,
      loopbackForward: bootstrap.loopbackForward,
    };
    const assertTransport = deps.assertInfisicalTransport ?? assertPdoDevVaultTransport;
    await assertTransport(transportConfig);
    const readerConfig = {
      siteUrl: bootstrap.siteUrl,
      caPath: bootstrap.caPath,
      clientId: bootstrap.clientId,
      clientSecret: bootstrap.clientSecret,
      projectId: bootstrap.projectId,
      secretPath: bootstrap.secretPath,
      loopbackForward: bootstrap.loopbackForward,
    };
    const readSecret = deps.readInfisicalSecret ?? readPdoDevDatabaseUrl;
    const directUrl = await readSecret(readerConfig);
    const derived = parseAndDerive(directUrl, deps, 'dev_database_bootstrap_invalid');
    return { url: derived.url, mode: 'infisical', safe: derived.safe };
  } catch (error) {
    const vaultFailure = mapVaultFailure(error);
    if (vaultFailure) throw vaultFailure;
    fail('dev_database_bootstrap_invalid');
  }
}

async function resolveSops(env, deps) {
  try {
    const decryptSopsField = deps.decryptSopsField ?? (() => defaultDecryptSopsField(deps));
    const directUrl = await decryptSopsField();
    const derived = parseAndDerive(directUrl, deps, 'dev_database_sops_failed');
    return { url: derived.url, mode: 'sops', safe: derived.safe };
  } catch (error) {
    const vaultFailure = mapVaultFailure(error);
    if (vaultFailure) throw vaultFailure;
    fail('dev_database_sops_failed');
  }
}

export async function resolveOrdinaryDevDatabase({ env = process.env, deps = {} } = {}) {
  const sourceEnv = env && typeof env === 'object' ? env : {};
  const raw = sourceEnv[PDO_DEV_DATABASE_SOURCE_ENV];
  let mode;
  if (raw === undefined || raw === '') mode = 'env';
  else if (raw === 'env' || raw === 'infisical' || raw === 'sops') mode = raw;
  else fail('dev_database_source_invalid');
  if (mode === 'env') return { url: legacyDatabaseUrl(sourceEnv), mode: 'env' };
  if (hasAmbientDatabaseUrl(sourceEnv)) fail('dev_database_source_conflict');
  if (mode === 'infisical') return resolveInfisical(sourceEnv, deps ?? {});
  return resolveSops(sourceEnv, deps ?? {});
}

export function sanitizeDevChildEnv(env, mode) {
  if (mode === 'env') return { ...env };
  if (mode !== 'infisical' && mode !== 'sops') fail('dev_database_source_invalid');
  const result = {};
  for (const [key, value] of Object.entries(env ?? {})) {
    if (STRIP_EXACT.has(key) || STRIP_PREFIXES.some(prefix => key.startsWith(prefix))) continue;
    result[key] = value;
  }
  return result;
}
