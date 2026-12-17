import { X509Certificate, createHash } from 'node:crypto';
import { readFileSync, realpathSync, statSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';

export const PDO_DEV_PROJECT_REF = 'sziabjtbrpduyuydcfog';
export const PDO_DEV_DATABASE_ROLE = 'pdo_dev_app';
export const PDO_DEV_DATABASE_NAME = '/postgres';
export const PDO_DEV_SUPABASE_CA_PATH = path.join(
  process.env.LOCALAPPDATA ?? '',
  'PDO',
  'development-supabase',
  'supabase-prod-ca-2021.crt',
);
export const PDO_DEV_SUPABASE_CA_FILE_SHA256 = '1dcaafbf6fda7f21e34ff35825c1a1354408ea11e5839157e690af851c73453a';
export const PDO_DEV_SUPABASE_CA_FINGERPRINT256 = '807025ad50d4ed219d2c9c7d299c004f824eb00cf7f65afef607d07b72e6cafa';
export const PDO_DEV_SUPABASE_CA_FINGERPRINT256_COLON = '80:70:25:AD:50:D4:ED:21:9D:2C:9C:7D:29:9C:00:4F:82:4E:B0:0C:F7:F6:5A:FE:F6:07:D0:7B:72:E6:CA:FA';
export const PDO_DEV_POOLER_HOST = 'aws-1-ca-central-1.pooler.supabase.com';
export const PDO_DEV_DIRECT_HOST = `db.${PDO_DEV_PROJECT_REF}.supabase.co`;

const ERROR_TARGET = 'dev_database_target_invalid';
const ERROR_CA = 'dev_database_ca_invalid';

function fail(code) {
  const error = new Error(code);
  error.code = code;
  throw error;
}

function pathKey(value) {
  const resolved = path.resolve(value);
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
}

function isAllowedCaPath(candidate) {
  const key = pathKey(candidate);
  if (key === pathKey(PDO_DEV_SUPABASE_CA_PATH)) return true;
  const tempRoot = path.resolve(os.tmpdir());
  const relative = path.relative(tempRoot, path.resolve(candidate));
  return relative !== '' && !relative.startsWith('..') && !path.isAbsolute(relative);
}

export function normalizeX509Sha256(value) {
  if (typeof value !== 'string') fail(ERROR_CA);
  const normalized = value.trim().replaceAll(':', '').toLowerCase();
  if (!/^[0-9a-f]{64}$/.test(normalized)) fail(ERROR_CA);
  return normalized;
}

export function verifyPdoDevCa(caPath = PDO_DEV_SUPABASE_CA_PATH, deps = {}) {
  try {
    if (typeof caPath !== 'string' || caPath.trim() === '') fail(ERROR_CA);
    const resolved = path.resolve(caPath);
    if (!isAllowedCaPath(resolved)) fail(ERROR_CA);
    const realpathFn = deps.realpathSync ?? realpathSync;
    const real = realpathFn(resolved);
    if (!isAllowedCaPath(real)) fail(ERROR_CA);
    const statFn = deps.statSync ?? statSync;
    const stat = statFn(real);
    if (!stat.isFile() || stat.size === 0) fail(ERROR_CA);

    const readFn = deps.readFileSync ?? readFileSync;
    const bytes = readFn(real);
    const fileSha256 = createHash('sha256').update(bytes).digest('hex');
    const expectedFileSha256 = deps.expectedFileSha256 ?? PDO_DEV_SUPABASE_CA_FILE_SHA256;
    if (fileSha256 !== expectedFileSha256) fail(ERROR_CA);

    const Certificate = deps.X509Certificate ?? X509Certificate;
    const certificate = new Certificate(bytes);
    const fingerprint256 = normalizeX509Sha256(certificate.fingerprint256);
    const expected = normalizeX509Sha256(deps.expectedFingerprint256 ?? PDO_DEV_SUPABASE_CA_FINGERPRINT256);
    if (fingerprint256 !== expected) fail(ERROR_CA);

    return { caPath: resolved, fileSha256, fingerprint256 };
  } catch {
    fail(ERROR_CA);
  }
}

export function parsePdoDevDirectUrl(value) {
  try {
    if (typeof value !== 'string' || value === '' || value !== value.trim() || value.includes('#')) {
      fail(ERROR_TARGET);
    }
    const url = new URL(value);
    if (url.protocol !== 'postgresql:'
      || url.hostname !== PDO_DEV_DIRECT_HOST
      || url.port !== '5432'
      || url.pathname !== PDO_DEV_DATABASE_NAME
      || url.username !== PDO_DEV_DATABASE_ROLE
      || url.password === ''
      || url.search === '') {
      fail(ERROR_TARGET);
    }

    const query = url.search.slice(1).split('&');
    if (query.length !== 2) fail(ERROR_TARGET);
    const values = new Map();
    for (const pair of query) {
      const separator = pair.indexOf('=');
      if (separator <= 0 || pair.indexOf('=', separator + 1) !== -1) fail(ERROR_TARGET);
      const key = pair.slice(0, separator);
      const entry = pair.slice(separator + 1);
      if (values.has(key)) fail(ERROR_TARGET);
      values.set(key, entry);
    }
    if (values.size !== 2
      || values.get('sslmode') !== 'require'
      || values.get('channel_binding') !== 'require') {
      fail(ERROR_TARGET);
    }

    let password;
    try {
      password = decodeURIComponent(url.password);
    } catch {
      fail(ERROR_TARGET);
    }
    if (typeof password !== 'string' || password.length === 0) fail(ERROR_TARGET);

    const parsed = {
      username: PDO_DEV_DATABASE_ROLE,
      hostname: PDO_DEV_DIRECT_HOST,
      port: '5432',
      database: PDO_DEV_DATABASE_NAME,
    };
    Object.defineProperty(parsed, 'password', { value: password, enumerable: false });
    Object.defineProperty(parsed, 'directUrl', { value, enumerable: false });
    return parsed;
  } catch (error) {
    if (error?.code === ERROR_TARGET) throw error;
    fail(ERROR_TARGET);
  }
}

export function derivePdoDevVerifyFullUrl(parsed, caPath = PDO_DEV_SUPABASE_CA_PATH, deps = {}) {
  try {
    if (!parsed || typeof parsed !== 'object'
      || parsed.username !== PDO_DEV_DATABASE_ROLE
      || parsed.hostname !== PDO_DEV_DIRECT_HOST
      || parsed.port !== '5432'
      || parsed.database !== PDO_DEV_DATABASE_NAME
      || typeof parsed.password !== 'string'
      || parsed.password.length === 0) {
      fail(ERROR_TARGET);
    }
    const ca = verifyPdoDevCa(caPath, deps);
    const parameters = new URLSearchParams();
    parameters.set('sslmode', 'verify-full');
    parameters.set('sslrootcert', ca.caPath);
    parameters.set('channel_binding', 'prefer');
    const poolerUser = `${PDO_DEV_DATABASE_ROLE}.${PDO_DEV_PROJECT_REF}`;
    const url = `postgresql://${encodeURIComponent(poolerUser)}:${encodeURIComponent(parsed.password)}@${PDO_DEV_POOLER_HOST}:5432${PDO_DEV_DATABASE_NAME}?${parameters.toString()}`;
    const check = new URL(url);
    if (check.protocol !== 'postgresql:'
      || check.username !== poolerUser
      || check.hostname !== PDO_DEV_POOLER_HOST
      || check.port !== '5432'
      || check.pathname !== PDO_DEV_DATABASE_NAME
      || check.searchParams.get('sslmode') !== 'verify-full'
      || check.searchParams.get('sslrootcert') !== ca.caPath
      || check.searchParams.get('channel_binding') !== 'prefer') {
      fail(ERROR_TARGET);
    }
    return {
      url,
      safe: {
        projectRef: PDO_DEV_PROJECT_REF,
        role: PDO_DEV_DATABASE_ROLE,
        database: PDO_DEV_DATABASE_NAME,
        poolerHost: PDO_DEV_POOLER_HOST,
        tlsMode: 'verify-full',
      },
    };
  } catch (error) {
    if (error?.code === ERROR_TARGET || error?.code === ERROR_CA) throw error;
    fail(ERROR_TARGET);
  }
}
