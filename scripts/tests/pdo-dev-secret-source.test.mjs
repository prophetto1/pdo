import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { PDO_DEV_VAULT_CA_PATH, PDO_DEV_VAULT_ORIGIN, PdoDevVaultFailure } from '../lib/pdo-dev-infisical.mjs';
import {
  PDO_DEV_DATABASE_SOURCE_ENV,
  decodeSopsExtractedScalar,
  defaultDecryptSopsField,
  legacyDatabaseUrl,
  resolveOrdinaryDevDatabase,
  sanitizeDevChildEnv,
} from '../lib/pdo-dev-secret-source.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const source = readFileSync(path.join(here, '../lib/pdo-dev-secret-source.mjs'), 'utf8');
const projectId = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee';
const syntheticDirect = 'postgresql://pdo_dev_app:SYNTHETIC_DIRECT_PASSWORD@db.sziabjtbrpduyuydcfog.supabase.co:5432/postgres?sslmode=require&channel_binding=require';
const syntheticDerived = {
  url: 'postgresql://pdo_dev_app.sziabjtbrpduyuydcfog:SYNTHETIC_DERIVED_PASSWORD@aws-1-ca-central-1.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert=C%3A%5Csynthetic%5Cca.crt&channel_binding=prefer',
  safe: { projectRef: 'sziabjtbrpduyuydcfog', role: 'pdo_dev_app' },
};
const validBootstrap = {
  PDO_DEV_INFISICAL_SITE_URL: PDO_DEV_VAULT_ORIGIN,
  PDO_DEV_INFISICAL_CA_PATH: PDO_DEV_VAULT_CA_PATH,
  PDO_DEV_INFISICAL_PROJECT_ID: projectId,
  PDO_DEV_INFISICAL_CLIENT_ID: 'synthetic-client-id',
  PDO_DEV_INFISICAL_CLIENT_SECRET: 'SYNTHETIC_CLIENT_SECRET',
  PDO_DEV_INFISICAL_SECRET_PATH: '/',
};

function fakeParse(value) {
  return { directUrl: value, username: 'pdo_dev_app', password: 'SYNTHETIC_DIRECT_PASSWORD' };
}

function fakeDerive(parsed) {
  assert.equal(parsed.directUrl, syntheticDirect);
  return syntheticDerived;
}

function baseDeps(overrides = {}) {
  return {
    readBootstrap: async () => ({ ...validBootstrap }),
    assertInfisicalTransport: async () => {},
    readInfisicalSecret: async () => syntheticDirect,
    decryptSopsField: async () => syntheticDirect,
    parseDirectUrl: fakeParse,
    deriveVerifyFullUrl: fakeDerive,
    ...overrides,
  };
}

test('legacyDatabaseUrl preserves exact precedence and empty-string shadowing', () => {
  assert.equal(PDO_DEV_DATABASE_SOURCE_ENV, 'PDO_DEV_DATABASE_SOURCE');
  assert.equal(legacyDatabaseUrl({ PDO_DATABASE_URL: '  first  ', PDO_DEV_DATABASE_URL: 'second' }), 'first');
  assert.equal(legacyDatabaseUrl({ PDO_DATABASE_URL: '', PDO_DEV_DATABASE_URL: '  second  ' }), '');
  assert.equal(legacyDatabaseUrl({ PDO_DEV_DATABASE_URL: '  second  ' }), 'second');
  assert.equal(legacyDatabaseUrl({}), '');
});

test('unset, empty, and env sources preserve legacy behavior and never call external dependencies', async () => {
  let calls = 0;
  const deps = new Proxy({}, {
    get() {
      calls += 1;
      return async () => { calls += 1; throw new Error('must not call'); };
    },
  });
  for (const env of [
    { PDO_DATABASE_URL: '  legacy  ', PDO_DEV_DATABASE_URL: 'other' },
    { PDO_DATABASE_URL: '', PDO_DEV_DATABASE_URL: '  other  ', [PDO_DEV_DATABASE_SOURCE_ENV]: '' },
    { PDO_DEV_DATABASE_URL: '  other  ', [PDO_DEV_DATABASE_SOURCE_ENV]: 'env' },
  ]) {
    const result = await resolveOrdinaryDevDatabase({ env, deps });
    assert.deepEqual(result, { url: legacyDatabaseUrl(env), mode: 'env' });
    assert.equal(Object.hasOwn(result, 'safe'), false);
  }
  assert.equal(calls, 0);
  const env = { PATH: 'keep', [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical', INFISICAL_TOKEN: 'secret', PDO_DATABASE_URL: 'legacy' };
  const envClone = sanitizeDevChildEnv(env, 'env');
  assert.deepEqual(envClone, env);
  assert.notEqual(envClone, env);
  assert.equal(env.INFISICAL_TOKEN, 'secret');
});

test('unknown source fails closed with no dependency calls', async () => {
  let calls = 0;
  const deps = new Proxy({}, {
    get() {
      calls += 1;
      return () => { calls += 1; throw new Error('must not call'); };
    },
  });
  for (const value of ['bogus', 'ENV', ' infisical ', null, 7]) {
    await assert.rejects(
      () => resolveOrdinaryDevDatabase({ env: { [PDO_DEV_DATABASE_SOURCE_ENV]: value }, deps }),
      error => error.code === 'dev_database_source_invalid' && error.message === 'dev_database_source_invalid',
    );
  }
  assert.equal(calls, 0);
});

test('infisical ambient conflicts fail before bootstrap, transport, or reader', async () => {
  let calls = 0;
  const deps = baseDeps({
    readBootstrap: async () => { calls += 1; return { ...validBootstrap }; },
    assertInfisicalTransport: async () => { calls += 1; },
    readInfisicalSecret: async () => { calls += 1; return syntheticDirect; },
  });
  for (const env of [
    { [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical', PDO_DATABASE_URL: 'ambient' },
    { [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical', PDO_DEV_DATABASE_URL: '  ambient  ' },
  ]) {
    await assert.rejects(
      () => resolveOrdinaryDevDatabase({ env, deps }),
      error => error.code === 'dev_database_source_conflict' && error.message === 'dev_database_source_conflict',
    );
  }
  assert.equal(calls, 0);
  const result = await resolveOrdinaryDevDatabase({
    env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical', PDO_DATABASE_URL: '', PDO_DEV_DATABASE_URL: '' },
    deps: baseDeps(),
  });
  assert.equal(result.mode, 'infisical');
});

test('infisical validates sealed bootstrap, calls transport before reader, derives verify-full, and returns safe metadata only', async () => {
  const order = [];
  const seen = {};
  let deriveArgs;
  const deps = baseDeps({
    readBootstrap: async (bootstrapPath) => { order.push('bootstrap'); seen.bootstrapPath = bootstrapPath; return { ...validBootstrap }; },
    assertInfisicalTransport: async (config) => { order.push('transport'); seen.transport = config; },
    readInfisicalSecret: async (config) => { order.push('reader'); seen.reader = config; return syntheticDirect; },
    parseDirectUrl: (value) => { order.push('parse'); seen.direct = value; return fakeParse(value); },
    deriveVerifyFullUrl: (...args) => { order.push('derive'); deriveArgs = args; return syntheticDerived; },
  });
  const result = await resolveOrdinaryDevDatabase({
    env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical', PDO_DEV_INFISICAL_BOOTSTRAP_FILE: 'C:/synthetic/bootstrap.yaml' },
    deps,
  });
  assert.deepEqual(order, ['bootstrap', 'transport', 'reader', 'parse', 'derive']);
  assert.equal(seen.bootstrapPath, 'C:/synthetic/bootstrap.yaml');
  assert.deepEqual(seen.transport, {
    siteUrl: PDO_DEV_VAULT_ORIGIN,
    caPath: PDO_DEV_VAULT_CA_PATH,
    loopbackForward: true,
  });
  assert.deepEqual(seen.reader, {
    siteUrl: PDO_DEV_VAULT_ORIGIN,
    caPath: PDO_DEV_VAULT_CA_PATH,
    clientId: validBootstrap.PDO_DEV_INFISICAL_CLIENT_ID,
    clientSecret: validBootstrap.PDO_DEV_INFISICAL_CLIENT_SECRET,
    projectId,
    secretPath: '/',
    loopbackForward: true,
  });
  assert.equal(seen.direct, syntheticDirect);
  assert.equal(deriveArgs.length, 1);
  assert.equal(deriveArgs[0].directUrl, syntheticDirect);
  assert.deepEqual(result, { url: syntheticDerived.url, mode: 'infisical', safe: syntheticDerived.safe });
  assert.equal(JSON.stringify(result.safe).includes('SYNTHETIC'), false);

  const defaultPathCalls = [];
  await resolveOrdinaryDevDatabase({
    env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical' },
    deps: baseDeps({
      readBootstrap: async (bootstrapPath) => {
        defaultPathCalls.push(bootstrapPath);
        return { ...validBootstrap, PDO_DEV_INFISICAL_LOOPBACK_FORWARD: false };
      },
      assertInfisicalTransport: async (config) => { seen.falseLoopback = config.loopbackForward; },
    }),
  });
  assert.equal(defaultPathCalls[0], path.join(process.env.LOCALAPPDATA ?? '', 'PDO', 'infisical-dev', 'runtime-bootstrap.sops.yaml'));
  assert.equal(seen.falseLoopback, false);
});

test('infisical rejects relative override and every invalid bootstrap shape before transport/reader', async () => {
  let externalCalls = 0;
  const transport = async () => { externalCalls += 1; };
  const reader = async () => { externalCalls += 1; return syntheticDirect; };
  await assert.rejects(
    () => resolveOrdinaryDevDatabase({
      env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical', PDO_DEV_INFISICAL_BOOTSTRAP_FILE: 'relative/bootstrap.yaml' },
      deps: baseDeps({
        readBootstrap: async () => { externalCalls += 1; return { ...validBootstrap }; },
        assertInfisicalTransport: transport,
        readInfisicalSecret: reader,
      }),
    }),
    /dev_database_bootstrap_invalid/,
  );
  assert.equal(externalCalls, 0);

  const invalidBootstraps = [
    null,
    [],
    'not an object',
    { ...validBootstrap, EXTRA_FIELD: 'x' },
    { ...validBootstrap, PDO_DEV_INFISICAL_SITE_URL: undefined },
    { ...validBootstrap, PDO_DEV_INFISICAL_SITE_URL: 'http://jwc-vault.internal:24811' },
    { ...validBootstrap, PDO_DEV_INFISICAL_SITE_URL: 'https://jwc-vault.internal:24811/' },
    { ...validBootstrap, PDO_DEV_INFISICAL_SITE_URL: 'https://jwc-vault.internal:24812' },
    { ...validBootstrap, PDO_DEV_INFISICAL_CA_PATH: 'relative/vault-ca.pem' },
    { ...validBootstrap, PDO_DEV_INFISICAL_CA_PATH: 'C:/Windows/system-root.pem' },
    { ...validBootstrap, PDO_DEV_INFISICAL_PROJECT_ID: 'not-a-uuid' },
    { ...validBootstrap, PDO_DEV_INFISICAL_PROJECT_ID: '' },
    { ...validBootstrap, PDO_DEV_INFISICAL_CLIENT_ID: '' },
    { ...validBootstrap, PDO_DEV_INFISICAL_CLIENT_SECRET: '   ' },
    { ...validBootstrap, PDO_DEV_INFISICAL_SECRET_PATH: 'no-leading-slash' },
    { ...validBootstrap, PDO_DEV_INFISICAL_SECRET_PATH: '' },
    { ...validBootstrap, PDO_DEV_INFISICAL_LOOPBACK_FORWARD: 'true' },
    { ...validBootstrap, PDO_DEV_INFISICAL_LOOPBACK_FORWARD: null },
    Object.fromEntries(Object.entries(validBootstrap).filter(([key]) => key !== 'PDO_DEV_INFISICAL_CLIENT_SECRET')),
  ];
  for (const bootstrap of invalidBootstraps) {
    await assert.rejects(
      () => resolveOrdinaryDevDatabase({
        env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical' },
        deps: baseDeps({
          readBootstrap: async () => bootstrap,
          assertInfisicalTransport: transport,
          readInfisicalSecret: reader,
        }),
      }),
      error => error.code === 'dev_database_bootstrap_invalid' && !String(error).includes('SYNTHETIC_CLIENT_SECRET'),
    );
  }
  assert.equal(externalCalls, 0);
});

test('infisical preserves vault failure codes, stops on transport failure, and redacts all other failures', async () => {
  let readerCalls = 0;
  await assert.rejects(
    () => resolveOrdinaryDevDatabase({
      env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical' },
      deps: baseDeps({
        assertInfisicalTransport: async () => { throw new PdoDevVaultFailure('vault_unavailable'); },
        readInfisicalSecret: async () => { readerCalls += 1; return syntheticDirect; },
      }),
    }),
    error => error instanceof PdoDevVaultFailure && error.code === 'vault_unavailable',
  );
  assert.equal(readerCalls, 0);

  for (const readerError of [new PdoDevVaultFailure('vault_entry_missing'), new PdoDevVaultFailure('vault_denied'), new PdoDevVaultFailure('vault_entry_invalid')]) {
    await assert.rejects(
      () => resolveOrdinaryDevDatabase({
        env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical' },
        deps: baseDeps({
          readInfisicalSecret: async () => { throw readerError; },
        }),
      }),
      error => error instanceof PdoDevVaultFailure && error.code === readerError.code,
    );
  }

  for (const deps of [
    baseDeps({ readBootstrap: async () => { throw new Error('raw bootstrap secret SYNTHETIC_CLIENT_SECRET'); } }),
    baseDeps({ assertInfisicalTransport: async () => { throw new Error('raw transport detail'); } }),
    baseDeps({ readInfisicalSecret: async () => { throw new Error('raw reader detail SYNTHETIC_DIRECT_PASSWORD'); } }),
    baseDeps({ parseDirectUrl: () => { throw new Error('raw parse detail'); } }),
    baseDeps({ deriveVerifyFullUrl: () => { throw new Error('raw derive detail'); } }),
  ]) {
    await assert.rejects(
      () => resolveOrdinaryDevDatabase({ env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical' }, deps }),
      error => error.code === 'dev_database_bootstrap_invalid'
        && !String(error).includes('SYNTHETIC_CLIENT_SECRET')
        && !String(error).includes('SYNTHETIC_DIRECT_PASSWORD')
        && !String(error).includes('raw '),
    );
  }
});

test('sops recovery validates direct URL, checks ambient conflict first, maps failures safely, and returns safe metadata', async () => {
  const order = [];
  let deriveArgs;
  const deps = baseDeps({
    decryptSopsField: async () => { order.push('decrypt'); return syntheticDirect; },
    parseDirectUrl: (value) => { order.push('parse'); assert.equal(value, syntheticDirect); return fakeParse(value); },
    deriveVerifyFullUrl: (...args) => { order.push('derive'); deriveArgs = args; return syntheticDerived; },
  });
  const result = await resolveOrdinaryDevDatabase({ env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'sops' }, deps });
  assert.deepEqual(order, ['decrypt', 'parse', 'derive']);
  assert.equal(deriveArgs.length, 1);
  assert.deepEqual(result, { url: syntheticDerived.url, mode: 'sops', safe: syntheticDerived.safe });
  assert.equal(JSON.stringify(result.safe).includes('SYNTHETIC'), false);

  let calls = 0;
  await assert.rejects(
    () => resolveOrdinaryDevDatabase({
      env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'sops', PDO_DATABASE_URL: 'ambient' },
      deps: baseDeps({ decryptSopsField: async () => { calls += 1; return syntheticDirect; } }),
    }),
    error => error.code === 'dev_database_source_conflict',
  );
  assert.equal(calls, 0);

  for (const bad of [null, '', '   ', 42]) {
    await assert.rejects(
      () => resolveOrdinaryDevDatabase({
        env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'sops' },
        deps: baseDeps({ decryptSopsField: async () => bad }),
      }),
      error => error.code === 'dev_database_sops_failed',
    );
  }

  for (const failureDeps of [
    baseDeps({ decryptSopsField: async () => { throw new Error('stdout SYNTHETIC_CLIENT_SECRET stderr hidden'); } }),
    baseDeps({ parseDirectUrl: () => { throw new Error('raw parse SYNTHETIC_DIRECT_PASSWORD'); } }),
    baseDeps({ deriveVerifyFullUrl: () => { throw new Error('raw derive'); } }),
  ]) {
    await assert.rejects(
      () => resolveOrdinaryDevDatabase({ env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'sops' }, deps: failureDeps }),
      error => error.code === 'dev_database_sops_failed'
        && error.message === 'dev_database_sops_failed'
        && !String(error).includes('SYNTHETIC_CLIENT_SECRET')
        && !String(error).includes('SYNTHETIC_DIRECT_PASSWORD')
        && !String(error).includes('raw '),
    );
  }
});

test('sanitizeDevChildEnv strips all bootstrap/credential/SOPS/PG keys only in non-env modes', () => {
  const input = {
    PATH: 'C:/bin',
    TEMP: 'C:/temp',
    USERPROFILE: 'C:/Users/test',
    UV_PROJECT_ENVIRONMENT: 'pdo-api-env',
    PDO_SESSION_TOKEN: 'fixture-session-token',
    PDO_INTERNAL_OPEN: '1',
    PDO_DATABASE_MODE: 'postgres',
    LOGFIRE_ENABLED: '0',
    OTEL_EXPORTER_OTLP_ENDPOINT: 'http://127.0.0.1:4318',
    UNRELATED: 'keep-me',
    [PDO_DEV_DATABASE_SOURCE_ENV]: 'infisical',
    PDO_DEV_DATABASE_URL: 'ambient-strip',
    PDO_DATABASE_URL: 'legacy-strip',
    PDO_PROD_DATABASE_URL: 'prod-strip',
    PDO_TEST_DATABASE_ADMIN_URL: 'test-admin-strip',
    SUPABASE_ACCESS_TOKEN: 'supabase-strip',
    PDO_MIGRATION_DATABASE_URL: 'migration-strip',
    INFISICAL_TOKEN: 'token-strip',
    INFISICAL_OTHER: 'other-strip',
    PDO_DEV_INFISICAL_CLIENT_SECRET: 'client-secret-strip',
    PDO_DEV_INFISICAL_LOOPBACK_FORWARD: 'true',
    SOPS_AGE_KEY_FILE: 'age-file-strip',
    SOPS_AGE_KEY: 'age-key-strip',
    PGSSLROOTCERT: 'pg-root-strip',
    PGPASSFILE: 'pgpass-strip',
    PGSERVICE: 'service-strip',
    PGSERVICEFILE: 'service-file-strip',
  };
  const before = { ...input };
  for (const mode of ['infisical', 'sops']) {
    const result = sanitizeDevChildEnv(input, mode);
    assert.notEqual(result, input);
    assert.deepEqual(input, before);
    for (const key of [
      'PDO_DEV_DATABASE_SOURCE', 'PDO_DEV_DATABASE_URL', 'PDO_DATABASE_URL', 'PDO_PROD_DATABASE_URL',
      'PDO_TEST_DATABASE_ADMIN_URL', 'SUPABASE_ACCESS_TOKEN', 'PDO_MIGRATION_DATABASE_URL',
      'INFISICAL_TOKEN', 'INFISICAL_OTHER', 'PDO_DEV_INFISICAL_CLIENT_SECRET',
      'PDO_DEV_INFISICAL_LOOPBACK_FORWARD', 'SOPS_AGE_KEY_FILE', 'SOPS_AGE_KEY',
      'PGSSLROOTCERT', 'PGPASSFILE', 'PGSERVICE', 'PGSERVICEFILE',
    ]) {
      assert.equal(Object.hasOwn(result, key), false, `${mode} should strip ${key}`);
    }
    assert.equal(result.PATH, 'C:/bin');
    assert.equal(result.TEMP, 'C:/temp');
    assert.equal(result.USERPROFILE, 'C:/Users/test');
    assert.equal(result.UV_PROJECT_ENVIRONMENT, 'pdo-api-env');
    assert.equal(result.PDO_SESSION_TOKEN, 'fixture-session-token');
    assert.equal(result.PDO_INTERNAL_OPEN, '1');
    assert.equal(result.PDO_DATABASE_MODE, 'postgres');
    assert.equal(result.LOGFIRE_ENABLED, '0');
    assert.equal(result.OTEL_EXPORTER_OTLP_ENDPOINT, 'http://127.0.0.1:4318');
    assert.equal(result.UNRELATED, 'keep-me');
  }
  assert.throws(() => sanitizeDevChildEnv(input, 'unknown'), /dev_database_source_invalid/);
});

test('default SOPS decoder accepts raw scalar and quoted JSON scalar with line-ending normalization only', () => {
  const raw = syntheticDirect;
  assert.equal(decodeSopsExtractedScalar(raw), raw);
  assert.equal(decodeSopsExtractedScalar(raw + '\n'), raw);
  assert.equal(decodeSopsExtractedScalar(raw + '\r\n'), raw);
  assert.equal(decodeSopsExtractedScalar(JSON.stringify(raw) + '\n'), raw);
  assert.equal(decodeSopsExtractedScalar(JSON.stringify(raw) + '\r\n'), raw);
  const quotedPassword = 'postgresql://pdo_dev_app:p%22%5Cq@db.sziabjtbrpduyuydcfog.supabase.co:5432/postgres?sslmode=require&channel_binding=require';
  assert.equal(decodeSopsExtractedScalar(JSON.stringify(quotedPassword)), quotedPassword);
  assert.equal(decodeSopsExtractedScalar(raw + ' \n'), raw + ' ');

  const secretMarker = 'SYNTHETIC_SOPS_OUTPUT_SECRET_123';
  for (const bad of [
    '',
    '\n',
    '\r\n',
    '   \n',
    '\t\n',
    `${raw}\n${raw}\n`,
    `"${secretMarker}`,
    `"${secretMarker}\\q"`,
    JSON.stringify({ value: secretMarker }),
    JSON.stringify([secretMarker]),
    `${secretMarker}\u0000suffix\n`,
    JSON.stringify(`${secretMarker}\nsecond-line`),
    null,
    undefined,
    42,
    Buffer.from(secretMarker),
  ]) {
    assert.throws(
      () => decodeSopsExtractedScalar(bad),
      error => error.code === 'dev_database_sops_failed'
        && error.message === 'dev_database_sops_failed'
        && !String(error).includes(secretMarker),
    );
  }
});

test('actual defaultDecryptSopsField contract runs the pinned SOPS command and decodes raw or quoted scalar safely', () => {
  const raw = syntheticDirect;
  for (const [stdout, expected] of [
    [raw + '\n', raw],
    [raw + '\r\n', raw],
    [raw, raw],
    [JSON.stringify(raw) + '\n', raw],
  ]) {
    const calls = [];
    const value = defaultDecryptSopsField({
      spawnSync: (program, args, options) => {
        calls.push({ program, args, options });
        return { status: 0, stdout, stderr: 'ignored synthetic stderr' };
      },
    });
    assert.equal(value, expected);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].program, 'sops');
    assert.deepEqual(calls[0].args.slice(0, 5), [
      'decrypt', '--output-type', 'json', '--extract', '["PDO_DEV_DATABASE_URL"]',
    ]);
    assert.equal(calls[0].args[5].endsWith(path.join('secrets', 'dev', 'pdo-supabase.yaml')), true);
    assert.equal(calls[0].options.windowsHide, true);
    assert.equal(calls[0].options.encoding, 'utf8');
    assert.equal(calls[0].options.maxBuffer, 1024 * 1024);
    assert.equal(calls[0].options.timeout, 15000);
    assert.equal(Object.hasOwn(calls[0].options, 'shell'), false);
  }

  const secretMarker = 'SYNTHETIC_SOPS_FAILURE_SECRET_456';
  for (const result of [
    null,
    { status: 1, stdout: secretMarker, stderr: secretMarker },
    { status: 0, stdout: '' },
    { status: 0, stdout: `   \n${secretMarker}` },
    { status: 0, stdout: Buffer.from(secretMarker) },
    { status: 0, stdout: `{"value":"${secretMarker}"}\n` },
    { status: 0, stdout: `"${secretMarker}\n` },
    { status: 0, stdout: `${secretMarker}\n`, error: new Error(secretMarker) },
  ]) {
    assert.throws(
      () => defaultDecryptSopsField({ spawnSync: () => result }),
      error => error.code === 'dev_database_sops_failed'
        && error.message === 'dev_database_sops_failed'
        && !String(error).includes(secretMarker),
    );
  }
  assert.throws(
    () => defaultDecryptSopsField({ spawnSync: () => { throw new Error(secretMarker); } }),
    error => error.code === 'dev_database_sops_failed'
      && error.message === 'dev_database_sops_failed'
      && !String(error).includes(secretMarker),
  );
});

test('sops resolver uses the actual default decoder for raw/quoted scalars and strict canonical URL validation after decoding', async () => {
  for (const stdout of [syntheticDirect + '\r\n', syntheticDirect + '\n', JSON.stringify(syntheticDirect) + '\n']) {
    const order = [];
    const parsedValues = [];
    const result = await resolveOrdinaryDevDatabase({
      env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'sops' },
      deps: {
        spawnSync: () => {
          order.push('spawnSync');
          return { status: 0, stdout, stderr: 'ignored synthetic stderr' };
        },
        parseDirectUrl: (value) => {
          order.push('parse');
          parsedValues.push(value);
          return fakeParse(value);
        },
        deriveVerifyFullUrl: (parsed) => {
          order.push('derive');
          return fakeDerive(parsed);
        },
      },
    });
    assert.deepEqual(order, ['spawnSync', 'parse', 'derive']);
    assert.deepEqual(parsedValues, [syntheticDirect]);
    assert.deepEqual(result, { url: syntheticDerived.url, mode: 'sops', safe: syntheticDerived.safe });
  }

  for (const stdout of [
    'not-a-canonical-pdo-url\n',
    `${syntheticDirect} \n`,
    '\n',
    `"${syntheticDirect}\n`,
    `{"value":"${syntheticDirect}"}\n`,
  ]) {
    await assert.rejects(
      () => resolveOrdinaryDevDatabase({
        env: { [PDO_DEV_DATABASE_SOURCE_ENV]: 'sops' },
        deps: { spawnSync: () => ({ status: 0, stdout, stderr: 'ignored synthetic stderr' }) },
      }),
      error => error.code === 'dev_database_sops_failed'
        && error.message === 'dev_database_sops_failed'
        && !String(error).includes(syntheticDirect)
        && !String(error).includes('SYNTHETIC_DIRECT_PASSWORD'),
    );
  }
});

test('source contains required SOPS commands and contains no raw-output error paths or logs', () => {
  assert.match(source, /sops/);
  assert.match(source, /decrypt/);
  assert.match(source, /--output-type/);
  assert.match(source, /'json'/);
  assert.match(source, /--extract/);
  assert.match(source, /\[\"PDO_DEV_DATABASE_URL\"\]/);
  assert.match(source, /secrets.*dev.*pdo-supabase\.yaml/);
  assert.match(source, /windowsHide:\s*true/);
  assert.match(source, /encoding:\s*'utf8'/);
  assert.match(source, /maxBuffer:\s*1024\s*\*\s*1024/);
  assert.match(source, /runtime-bootstrap\.sops\.yaml/);
  assert.doesNotMatch(source, /shell:\s*true/);
  assert.doesNotMatch(source, /console\.(log|error|warn)/);
});
