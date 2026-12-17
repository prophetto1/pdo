import assert from 'node:assert/strict';
import { readFileSync as fsReadFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import {
  PDO_DEV_SECRET_NAME,
  PDO_VAULT_CA_FINGERPRINT256,
  PdoDevVaultFailure,
  assertPdoDevVaultTransport,
  normalizeX509Sha256,
  readPdoDevDatabaseUrl,
  verifyPdoDevVaultCa,
} from '../lib/pdo-dev-infisical.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const source = fsReadFileSync(path.join(here, '../lib/pdo-dev-infisical.mjs'), 'utf8');
const syntheticPem = '-----BEGIN CERTIFICATE-----\nU1lOVEhFVElDLVRFU1QtQ0EK\n-----END CERTIFICATE-----\n';
const syntheticPem2 = '-----BEGIN CERTIFICATE-----\nU1lOVEhFVElDLVRFU1QtQ0EyCg==\n-----END CERTIFICATE-----\n';
const colonPin = 'fd:af:61:3a:5d:e8:97:e9:48:b8:3a:a4:65:ff:99:ca:f3:f7:cc:eb:4c:1d:65:ed:45:4b:6e:d2:9b:33:26:d0';
const projectId = '11111111-2222-3333-4444-555555555555';
const syntheticDirect = 'postgresql://pdo_dev_app:SYNTHETIC_DIRECT_PASSWORD@db.sziabjtbrpduyuydcfog.supabase.co:5432/postgres?sslmode=require&channel_binding=require';
const syntheticValue = 'SYNTHETIC_DB_SECRET_VALUE_XYZ';
const config = {
  siteUrl: 'https://jwc-vault.internal:24811',
  caPath: 'synthetic-vault-ca.pem',
  clientId: 'synthetic-client-id',
  clientSecret: 'SYNTHETIC_CLIENT_SECRET',
  projectId,
  secretPath: '/',
  loopbackForward: true,
};

function ca(deps = {}) {
  return {
    verifyCa: () => ({ caPath: config.caPath, pem: syntheticPem, fingerprint256: PDO_VAULT_CA_FINGERPRINT256 }),
    ...deps,
  };
}

function jsonResponse(value, statusCode = 200) {
  return { statusCode, headers: { 'content-type': 'application/json' }, body: Buffer.from(JSON.stringify(value), 'utf8') };
}

function loginResponse(accessToken = 'synthetic-access-token') {
  return jsonResponse({ accessToken });
}

function secretResponse(overrides = {}) {
  return jsonResponse({
    secret: {
      workspace: projectId,
      environment: 'dev',
      secretPath: '/',
      type: 'shared',
      secretKey: PDO_DEV_SECRET_NAME,
      secretValueHidden: false,
      secretValue: syntheticValue,
      ...overrides,
    },
  });
}

function successRequest(calls) {
  return async (url, options, body) => {
    calls.push({ url, options, body });
    if (url.pathname === '/api/v1/auth/universal-auth/login') return loginResponse();
    if (url.pathname === `/api/v4/secrets/${PDO_DEV_SECRET_NAME}`) return secretResponse();
    throw new Error('unexpected request');
  };
}

test('verifies pinned vault CA with synthetic X509 and rejects malformed, wrong, bundled, or unreadable CA', () => {
  assert.equal(PDO_DEV_SECRET_NAME, 'PDO_DEV_DATABASE_URL');
  const fingerprint = colonPin;
  class Certificate {
    constructor() {
      this.fingerprint256 = fingerprint;
    }
  }
  const result = verifyPdoDevVaultCa('synthetic-vault-ca.pem', {
    readFileSync: () => Buffer.from(syntheticPem),
    X509Certificate: Certificate,
    expectedFingerprint256: colonPin,
  });
  assert.equal(result.caPath, 'synthetic-vault-ca.pem');
  assert.equal(result.pem, syntheticPem);
  assert.equal(result.fingerprint256, PDO_VAULT_CA_FINGERPRINT256);
  assert.equal(normalizeX509Sha256(colonPin), PDO_VAULT_CA_FINGERPRINT256);

  class WrongCertificate {
    constructor() {
      this.fingerprint256 = '00:'.repeat(31) + '00';
    }
  }
  for (const deps of [
    { readFileSync: () => Buffer.from(syntheticPem), X509Certificate: WrongCertificate },
    { readFileSync: () => Buffer.from(''), X509Certificate: Certificate },
    { readFileSync: () => Buffer.from(syntheticPem + syntheticPem2), X509Certificate: Certificate },
    { readFileSync: () => Buffer.from('not a certificate'), X509Certificate: Certificate },
    { readFileSync: () => { throw new Error('read failed'); }, X509Certificate: Certificate },
  ]) {
    assert.throws(
      () => verifyPdoDevVaultCa('synthetic-vault-ca.pem', deps),
      error => error instanceof PdoDevVaultFailure && error.code === 'vault_configuration_invalid',
    );
  }
  assert.throws(
    () => verifyPdoDevVaultCa('', { readFileSync: () => Buffer.from(syntheticPem), X509Certificate: Certificate }),
    /vault_configuration_invalid/,
  );
  assert.throws(
    () => verifyPdoDevVaultCa('synthetic-vault-ca.pem', {
      readFileSync: () => Buffer.from(syntheticPem),
      X509Certificate: Certificate,
      expectedFingerprint256: 'not-a-fingerprint',
    }),
    /vault_configuration_invalid/,
  );
});

test('reads only PDO_DEV_DATABASE_URL through login then secret GET with pinned TLS options', async () => {
  const calls = [];
  const value = await readPdoDevDatabaseUrl(config, ca({ request: successRequest(calls) }));
  assert.equal(value, syntheticValue);
  assert.equal(calls.length, 2);
  const [login, secret] = calls;
  assert.equal(login.url.pathname, '/api/v1/auth/universal-auth/login');
  assert.equal(login.options.method, 'POST');
  assert.deepEqual(JSON.parse(login.body), { clientId: config.clientId, clientSecret: config.clientSecret });
  assert.equal(login.options.ca[0], syntheticPem);
  assert.equal(login.options.rejectUnauthorized, true);
  assert.equal(login.options.agent, false);
  assert.equal(typeof login.options.lookup, 'function');
  assert.ok(login.options.signal instanceof AbortSignal);
  assert.equal(secret.options.signal, login.options.signal);

  assert.equal(secret.url.pathname, `/api/v4/secrets/${PDO_DEV_SECRET_NAME}`);
  assert.equal(secret.url.searchParams.get('projectId'), projectId);
  assert.equal(secret.url.searchParams.get('environment'), 'dev');
  assert.equal(secret.url.searchParams.get('secretPath'), '/');
  assert.equal(secret.url.searchParams.get('type'), 'shared');
  assert.equal(secret.url.searchParams.get('viewSecretValue'), 'true');
  assert.equal(secret.url.searchParams.get('includeImports'), 'false');
  assert.equal(secret.url.searchParams.get('expandSecretReferences'), 'false');
  assert.equal(secret.options.method, 'GET');
  assert.equal(secret.options.headers.Authorization, 'Bearer synthetic-access-token');
  assert.equal(secret.options.headers.Accept, 'application/json');
  assert.equal(secret.options.ca[0], syntheticPem);
  assert.equal(secret.options.rejectUnauthorized, true);

  let callbackResult;
  login.options.lookup('jwc-vault.internal', { all: true }, (error, address, family) => {
    callbackResult = { error, address, family };
  });
  assert.deepEqual(callbackResult, { error: null, address: [{ address: '127.0.0.1', family: 4 }], family: undefined });
  login.options.lookup('jwc-vault.internal', {}, (error, address, family) => {
    callbackResult = { error, address, family };
  });
  assert.deepEqual(callbackResult, { error: null, address: '127.0.0.1', family: 4 });
  assert.equal(secret.url.hostname, 'jwc-vault.internal');
});

test('uses one deadline signal and maps status, response-shape, network, timeout and oversize failures safely', async () => {
  for (const [status, code] of [[401, 'vault_denied'], [403, 'vault_denied'], [404, 'vault_entry_missing'], [500, 'vault_unavailable'], [302, 'vault_unavailable']]) {
    let calls = 0;
    const request = async (url) => {
      calls += 1;
      if (url.pathname.includes('/auth/')) return loginResponse();
      return { statusCode: status, headers: {}, body: '{"secret":{"private":"response-secret-marker"}}' };
    };
    await assert.rejects(
      () => readPdoDevDatabaseUrl(config, ca({ request })),
      error => error instanceof PdoDevVaultFailure && error.code === code && !String(error).includes('response-secret-marker'),
    );
    assert.equal(calls, 2);
  }

  const failures = [
    [() => ({ statusCode: 200, body: Buffer.from('not-json') }), 'vault_entry_invalid'],
    [() => ({ statusCode: 200, body: Buffer.from('{"secret":') }), 'vault_entry_invalid'],
    [() => ({ statusCode: 200, body: Buffer.from('x'.repeat(256 * 1024 + 1)) }), 'vault_entry_invalid'],
    [() => { throw new DOMException('The operation was aborted.', 'TimeoutError'); }, 'vault_unavailable'],
    [() => { throw Object.assign(new Error('network'), { code: 'ECONNREFUSED' }); }, 'vault_unavailable'],
    [() => { throw Object.assign(new Error('tls'), { code: 'DEPTH_ZERO_SELF_SIGNED_CERT' }); }, 'vault_unavailable'],
    [() => { throw Object.assign(new Error('tls'), { code: 'ERR_TLS_CERT_ALTNAME_INVALID' }); }, 'vault_unavailable'],
  ];
  for (const [failure, code] of failures) {
    let call = 0;
    const request = async (url) => {
      call += 1;
      if (url.pathname.includes('/auth/')) return loginResponse();
      return failure();
    };
    await assert.rejects(
      () => readPdoDevDatabaseUrl(config, ca({ request })),
      error => error instanceof PdoDevVaultFailure && error.code === code && !String(error).includes('SECRET'),
    );
    assert.equal(call, 2);
  }

  for (const [mutate, code] of [
    [value => ({ ...value, secret: { ...value.secret, workspace: 'other-project' } }), 'vault_entry_invalid'],
    [value => ({ ...value, secret: { ...value.secret, environment: 'prod' } }), 'vault_entry_invalid'],
    [value => ({ ...value, secret: { ...value.secret, secretPath: '/other' } }), 'vault_entry_invalid'],
    [value => ({ ...value, secret: { ...value.secret, type: 'personal' } }), 'vault_entry_invalid'],
    [value => ({ ...value, secret: { ...value.secret, secretKey: 'OTHER' } }), 'vault_entry_invalid'],
    [value => ({ ...value, secret: { ...value.secret, secretValueHidden: true } }), 'vault_entry_invalid'],
    [value => ({ ...value, secret: { ...value.secret, secretValue: '' } }), 'vault_entry_invalid'],
    [value => ({ ...value, secret: { ...value.secret, secretValue: '   ' } }), 'vault_entry_invalid'],
    [value => ({ ...value, secret: null }), 'vault_entry_invalid'],
    [value => ({ ...value, secret: { ...value.secret, secretValue: syntheticValue, private: 'do-not-echo' } }), null],
  ]) {
    const request = async (url) => {
      if (url.pathname.includes('/auth/')) return loginResponse();
      const payload = mutate({
        secret: {
          workspace: projectId, environment: 'dev', secretPath: '/', type: 'shared',
          secretKey: PDO_DEV_SECRET_NAME, secretValueHidden: false, secretValue: syntheticValue,
        },
      });
      return jsonResponse(payload);
    };
    if (code === null) {
      assert.equal(await readPdoDevDatabaseUrl(config, ca({ request })), syntheticValue);
    } else {
      await assert.rejects(
        () => readPdoDevDatabaseUrl(config, ca({ request })),
        error => error instanceof PdoDevVaultFailure && error.code === code,
      );
    }
  }

  for (const token of [null, '', ' line1\nline2 ', 'bad\r\ntoken']) {
    const request = async url => (url.pathname.includes('/auth/') ? jsonResponse({ accessToken: token }) : secretResponse());
    await assert.rejects(
      () => readPdoDevDatabaseUrl(config, ca({ request })),
      error => error instanceof PdoDevVaultFailure && error.code === 'vault_entry_invalid',
    );
  }
});

test('rejects invalid configuration before CA loading or request, and never includes config secrets in errors', async () => {
  let requestCalls = 0;
  let verifyCalls = 0;
  const deps = ca({
    verifyCa: () => { verifyCalls += 1; return { caPath: config.caPath, pem: syntheticPem, fingerprint256: PDO_VAULT_CA_FINGERPRINT256 }; },
    request: async () => { requestCalls += 1; return loginResponse(); },
  });
  for (const bad of [
    null,
    { ...config, siteUrl: '' },
    { ...config, siteUrl: 'http://jwc-vault.internal:24811' },
    { ...config, siteUrl: 'https://evil.invalid:24811' },
    { ...config, siteUrl: 'https://jwc-vault.internal' },
    { ...config, siteUrl: 'https://jwc-vault.internal:24811/' },
    { ...config, siteUrl: 'https://jwc-vault.internal:24811?x=1' },
    { ...config, siteUrl: 'https://user:pass@jwc-vault.internal:24811' },
    { ...config, siteUrl: 'https://jwc-vault.internal:24811#fragment' },
    { ...config, caPath: '' },
    { ...config, clientId: '' },
    { ...config, clientSecret: '   ' },
    { ...config, projectId: 'not-a-uuid' },
    { ...config, projectId: '' },
    { ...config, secretPath: 'relative/path' },
    { ...config, secretPath: '' },
    { ...config, loopbackForward: 'true' },
  ]) {
    await assert.rejects(
      () => readPdoDevDatabaseUrl(bad, deps),
      error => error instanceof PdoDevVaultFailure && error.code === 'vault_configuration_invalid'
        && !String(error).includes('SYNTHETIC_CLIENT_SECRET')
        && !String(error).includes('pass@'),
    );
  }
  assert.equal(verifyCalls, 0);
  assert.equal(requestCalls, 0);

  await assert.rejects(
    () => readPdoDevDatabaseUrl(config, ca({ verifyCa: () => { throw new PdoDevVaultFailure('vault_configuration_invalid'); } })),
    error => error instanceof PdoDevVaultFailure && error.code === 'vault_configuration_invalid',
  );
  await assert.rejects(
    () => readPdoDevDatabaseUrl(config, ca({ verifyCa: () => { throw new Error('raw CA failure detail'); } })),
    error => error instanceof PdoDevVaultFailure && error.code === 'vault_configuration_invalid' && !String(error).includes('raw CA'),
  );
});

test('transport preflight checks /api/status only with pinned CA and does not fetch the secret', async () => {
  const calls = [];
  const request = async (url, options, body) => {
    calls.push({ url, options, body });
    return { statusCode: 200, headers: {}, body: Buffer.from('{"status":"ok"}') };
  };
  await assertPdoDevVaultTransport({ siteUrl: config.siteUrl, caPath: config.caPath }, ca({ request }));
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url.pathname, '/api/status');
  assert.equal(calls[0].url.hostname, 'jwc-vault.internal');
  assert.equal(calls[0].options.method, 'GET');
  assert.equal(calls[0].options.ca[0], syntheticPem);
  assert.equal(calls[0].options.rejectUnauthorized, true);
  assert.equal(calls[0].options.agent, false);
  assert.equal(typeof calls[0].options.lookup, 'function');
  assert.equal(calls[0].body, undefined);

  for (const [requestImpl, code] of [
    [async () => ({ statusCode: 503, body: Buffer.from('service unavailable') }), 'vault_unavailable'],
    [async () => ({ statusCode: 404, body: Buffer.from('missing') }), 'vault_unavailable'],
    [async () => { throw new DOMException('timed out', 'TimeoutError'); }, 'vault_unavailable'],
    [async () => { throw Object.assign(new Error('tls failure'), { code: 'DEPTH_ZERO_SELF_SIGNED_CERT' }); }, 'vault_unavailable'],
    [async () => ({ statusCode: 200, body: Buffer.alloc(256 * 1024 + 1) }), 'vault_unavailable'],
  ]) {
    await assert.rejects(
      () => assertPdoDevVaultTransport({ siteUrl: config.siteUrl, caPath: config.caPath }, ca({ request: requestImpl })),
      error => error instanceof PdoDevVaultFailure && error.code === code,
    );
  }

  let transportRequests = 0;
  await assert.rejects(
    () => assertPdoDevVaultTransport({ siteUrl: config.siteUrl, caPath: config.caPath }, {
      verifyCa: () => { throw new PdoDevVaultFailure('vault_configuration_invalid'); },
      request: async () => { transportRequests += 1; return { statusCode: 200, body: '' }; },
    }),
    error => error instanceof PdoDevVaultFailure && error.code === 'vault_configuration_invalid',
  );
  assert.equal(transportRequests, 0);
});

test('the shared eight-second deadline abort maps delayed login or secret to vault_unavailable without hanging', { timeout: 25000 }, async () => {
  for (const delayedPath of ['/api/v1/auth/universal-auth/login', `/api/v4/secrets/${PDO_DEV_SECRET_NAME}`]) {
    const request = (url, options) => new Promise((resolve, reject) => {
      if (url.pathname === '/api/v1/auth/universal-auth/login' && delayedPath !== url.pathname) {
        resolve(loginResponse());
        return;
      }
      if (url.pathname.includes('/secrets/') && delayedPath !== url.pathname) {
        resolve(secretResponse());
        return;
      }
      options.signal.addEventListener('abort', () => {
        reject(new DOMException('The operation was aborted.', 'TimeoutError'));
      }, { once: true });
    });
    const started = Date.now();
    await assert.rejects(
      () => readPdoDevDatabaseUrl(config, ca({ request })),
      error => error instanceof PdoDevVaultFailure && error.code === 'vault_unavailable',
    );
    assert.ok(Date.now() - started >= 7900);
  }
});

test('source uses pinned TLS options, bounded response size, timeout, and forbidden insecure flags absent', () => {
  assert.match(source, /rejectUnauthorized:\s*true/);
  assert.match(source, /ca:\s*\[ca\.pem\]/);
  assert.match(source, /agent:\s*false/);
  assert.match(source, /AbortSignal\.timeout\(8000\)/);
  assert.match(source, /AbortSignal\.timeout\(1000\)/);
  assert.match(source, /256\s*\*\s*1024/);
  for (const forbidden of [
    /NODE_TLS_REJECT_UNAUTHORIZED/,
    /NODE_EXTRA_CA_CERTS/,
    /rootCertificates/,
    /enableTrace/,
    /rejectUnauthorized:\s*false/,
    /system.*roots/i,
  ]) {
    assert.doesNotMatch(source, forbidden);
  }
});
