import { X509Certificate } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { request as httpsRequest } from 'node:https';
import path from 'node:path';
import { normalizeX509Sha256 } from './pdo-dev-database-target.mjs';

export { normalizeX509Sha256 };

export const PDO_DEV_SECRET_NAME = 'PDO_DEV_DATABASE_URL';
export const PDO_VAULT_CA_FINGERPRINT256 = 'fdaf613a5de897e948b83aa465ff99caf3f7cceb4c1d65ed454b6ed29b3326d0';
export const PDO_DEV_VAULT_CA_PATH = path.join(
  process.env.LOCALAPPDATA ?? '',
  'PDO',
  'infisical-dev',
  'vault-ca.pem',
);
export const PDO_DEV_VAULT_ORIGIN = 'https://jwc-vault.internal:24811';

const MAX_RESPONSE_BYTES = 256 * 1024;
const VAULT_FAILURE_CODES = new Set([
  'vault_configuration_invalid',
  'vault_unavailable',
  'vault_denied',
  'vault_entry_missing',
  'vault_entry_invalid',
]);
const PROJECT_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const PEM_BLOCK_PATTERN = /-----BEGIN CERTIFICATE-----[\s\S]*?-----END CERTIFICATE-----/g;

export class PdoDevVaultFailure extends Error {
  constructor(code) {
    const safeCode = VAULT_FAILURE_CODES.has(code) ? code : 'vault_unavailable';
    super(safeCode);
    this.name = 'PdoDevVaultFailure';
    this.code = safeCode;
  }
}

function fail(code) {
  throw new PdoDevVaultFailure(code);
}

function validateOrigin(siteUrl) {
  if (typeof siteUrl !== 'string' || siteUrl === '' || siteUrl !== siteUrl.trim()) fail('vault_configuration_invalid');
  let origin;
  try {
    origin = new URL(siteUrl);
  } catch {
    fail('vault_configuration_invalid');
  }
  if (origin.protocol !== 'https:'
    || origin.hostname !== 'jwc-vault.internal'
    || origin.port === ''
    || origin.pathname !== '/'
    || origin.username !== ''
    || origin.password !== ''
    || origin.search !== ''
    || origin.hash !== ''
    || origin.origin !== siteUrl) {
    fail('vault_configuration_invalid');
  }
  return origin;
}

function validateReaderConfig(config) {
  if (!config || typeof config !== 'object') fail('vault_configuration_invalid');
  const {
    siteUrl,
    caPath,
    clientId,
    clientSecret,
    projectId,
    secretPath = '/',
  } = config;
  const origin = validateOrigin(siteUrl);
  if (typeof caPath !== 'string' || caPath.trim() === '') fail('vault_configuration_invalid');
  if (typeof clientId !== 'string' || clientId.trim() === '') fail('vault_configuration_invalid');
  if (typeof clientSecret !== 'string' || clientSecret.trim() === '') fail('vault_configuration_invalid');
  if (typeof projectId !== 'string' || !PROJECT_ID_PATTERN.test(projectId)) fail('vault_configuration_invalid');
  if (typeof secretPath !== 'string' || !secretPath.startsWith('/')) fail('vault_configuration_invalid');
  let loopbackForward = config.loopbackForward;
  if (loopbackForward === undefined) loopbackForward = false;
  if (typeof loopbackForward !== 'boolean') fail('vault_configuration_invalid');
  return { origin, siteUrl, caPath, clientId, clientSecret, projectId, secretPath, loopbackForward };
}

function validateTransportConfig(config) {
  if (!config || typeof config !== 'object') fail('vault_configuration_invalid');
  const origin = validateOrigin(config.siteUrl);
  if (typeof config.caPath !== 'string' || config.caPath.trim() === '') fail('vault_configuration_invalid');
  let loopbackForward = config.loopbackForward;
  if (loopbackForward === undefined) loopbackForward = true;
  if (typeof loopbackForward !== 'boolean') fail('vault_configuration_invalid');
  return { origin, siteUrl: config.siteUrl, caPath: config.caPath, loopbackForward };
}

export function verifyPdoDevVaultCa(caPath = PDO_DEV_VAULT_CA_PATH, deps = {}) {
  try {
    if (typeof caPath !== 'string' || caPath.trim() === '') fail('vault_configuration_invalid');
    const reader = deps.readFileSync ?? readFileSync;
    const bytes = reader(caPath);
    const text = Buffer.isBuffer(bytes) ? bytes.toString('utf8') : String(bytes ?? '');
    const blocks = text.match(PEM_BLOCK_PATTERN);
    if (!blocks || blocks.length !== 1 || text.trim() !== blocks[0].trim()) fail('vault_configuration_invalid');
    const Certificate = deps.X509Certificate ?? X509Certificate;
    const certificate = new Certificate(text);
    const candidate = normalizeX509Sha256(certificate.fingerprint256);
    const configured = normalizeX509Sha256(deps.expectedFingerprint256 ?? PDO_VAULT_CA_FINGERPRINT256);
    if (candidate !== configured) fail('vault_configuration_invalid');
    return { caPath, pem: text, fingerprint256: candidate };
  } catch (error) {
    if (error instanceof PdoDevVaultFailure) throw error;
    fail('vault_configuration_invalid');
  }
}

function loopbackLookup(hostname, options, callback) {
  if (options && typeof options === 'object' && options.all) {
    callback(null, [{ address: '127.0.0.1', family: 4 }]);
    return;
  }
  callback(null, '127.0.0.1', 4);
}

function responseTooLarge() {
  const error = new Error('response_too_large');
  error.code = 'PDO_VAULT_RESPONSE_TOO_LARGE';
  return error;
}

function defaultRequest(url, options, body) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (callback, value) => {
      if (settled) return;
      settled = true;
      callback(value);
    };
    let request;
    try {
      request = httpsRequest(url, options, (response) => {
        const chunks = [];
        let total = 0;
        response.on('data', (chunk) => {
          total += chunk.length;
          if (total > MAX_RESPONSE_BYTES) {
            response.destroy();
            finish(reject, responseTooLarge());
            return;
          }
          chunks.push(chunk);
        });
        response.once('error', () => finish(reject, new Error('response_error')));
        response.once('aborted', () => finish(reject, new Error('response_aborted')));
        response.once('end', () => {
          finish(resolve, {
            statusCode: response.statusCode,
            headers: response.headers,
            body: Buffer.concat(chunks),
          });
        });
      });
    } catch {
      finish(reject, new Error('request_error'));
      return;
    }
    request.once('error', () => finish(reject, new Error('request_error')));
    try {
      if (body !== undefined && body !== null) request.write(body);
      request.end();
    } catch {
      request.destroy?.();
      finish(reject, new Error('request_error'));
    }
  });
}

async function requestJson(url, options, body, request, invalidCode) {
  let response;
  try {
    response = await request(url, options, body);
  } catch (error) {
    if (error instanceof PdoDevVaultFailure) throw error;
    if (error?.code === 'PDO_VAULT_RESPONSE_TOO_LARGE') fail(invalidCode);
    fail('vault_unavailable');
  }
  if (!response || typeof response.statusCode !== 'number') fail('vault_unavailable');
  if (response.statusCode === 401 || response.statusCode === 403) fail('vault_denied');
  if (response.statusCode === 404) fail('vault_entry_missing');
  if (response.statusCode !== 200) fail('vault_unavailable');
  const bytes = Buffer.isBuffer(response.body)
    ? response.body
    : Buffer.from(response.body ?? '', 'utf8');
  if (bytes.length > MAX_RESPONSE_BYTES) fail(invalidCode);
  try {
    return JSON.parse(bytes.toString('utf8'));
  } catch {
    fail(invalidCode);
  }
}

async function requestStatus(url, options, request) {
  let response;
  try {
    response = await request(url, options, undefined);
  } catch (error) {
    if (error instanceof PdoDevVaultFailure && error.code === 'vault_configuration_invalid') throw error;
    fail('vault_unavailable');
  }
  if (!response || response.statusCode !== 200) fail('vault_unavailable');
  const bytes = Buffer.isBuffer(response.body)
    ? response.body
    : Buffer.from(response.body ?? '', 'utf8');
  if (bytes.length > MAX_RESPONSE_BYTES) fail('vault_unavailable');
}

function loadVaultCa(caPath, deps) {
  try {
    const loaded = deps.verifyCa
      ? deps.verifyCa(caPath)
      : verifyPdoDevVaultCa(caPath, deps);
    if (!loaded || typeof loaded.pem !== 'string' || loaded.pem.trim() === '') fail('vault_configuration_invalid');
    return loaded;
  } catch (error) {
    if (error instanceof PdoDevVaultFailure) throw error;
    fail('vault_configuration_invalid');
  }
}

function baseRequestOptions(ca, loopbackForward, signal) {
  const options = {
    ca: [ca.pem],
    rejectUnauthorized: true,
    agent: false,
    signal,
  };
  if (loopbackForward) options.lookup = loopbackLookup;
  return options;
}

export async function readPdoDevDatabaseUrl(config, deps = {}) {
  const validated = validateReaderConfig(config);
  const ca = loadVaultCa(validated.caPath, deps);
  const request = deps.request ?? defaultRequest;
  const signal = AbortSignal.timeout(8000);
  const options = baseRequestOptions(ca, validated.loopbackForward, signal);

  const loginUrl = new URL('/api/v1/auth/universal-auth/login', validated.origin);
  const login = await requestJson(
    loginUrl,
    {
      ...options,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
    },
    JSON.stringify({ clientId: validated.clientId, clientSecret: validated.clientSecret }),
    request,
    'vault_entry_invalid',
  );
  const accessToken = login?.accessToken;
  if (typeof accessToken !== 'string' || accessToken.trim() === '' || /[\r\n]/.test(accessToken)) {
    fail('vault_entry_invalid');
  }

  const secretUrl = new URL(`/api/v4/secrets/${PDO_DEV_SECRET_NAME}`, validated.origin);
  const parameters = new URLSearchParams();
  parameters.set('projectId', validated.projectId);
  parameters.set('environment', 'dev');
  parameters.set('secretPath', validated.secretPath);
  parameters.set('type', 'shared');
  parameters.set('viewSecretValue', 'true');
  parameters.set('includeImports', 'false');
  parameters.set('expandSecretReferences', 'false');
  secretUrl.search = parameters.toString();

  const response = await requestJson(
    secretUrl,
    {
      ...options,
      method: 'GET',
      headers: {
        Authorization: `Bearer ${accessToken}`,
        Accept: 'application/json',
      },
    },
    undefined,
    request,
    'vault_entry_invalid',
  );
  const secret = response?.secret;
  if (!secret || typeof secret !== 'object' || Array.isArray(secret)
    || secret.workspace !== validated.projectId
    || secret.environment !== 'dev'
    || secret.secretPath !== validated.secretPath
    || secret.type !== 'shared'
    || secret.secretKey !== PDO_DEV_SECRET_NAME
    || secret.secretValueHidden !== false
    || typeof secret.secretValue !== 'string'
    || secret.secretValue.trim() === '') {
    fail('vault_entry_invalid');
  }
  return secret.secretValue;
}

export async function assertPdoDevVaultTransport(config, deps = {}) {
  const validated = validateTransportConfig(config);
  const ca = loadVaultCa(validated.caPath, deps);
  const request = deps.request ?? defaultRequest;
  const signal = AbortSignal.timeout(1000);
  const options = baseRequestOptions(ca, validated.loopbackForward, signal);
  const statusUrl = new URL('/api/status', validated.origin);
  await requestStatus(statusUrl, {
    ...options,
    method: 'GET',
    headers: { Accept: 'application/json' },
  }, request);
}
