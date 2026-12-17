import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { connect, createServer } from 'node:net';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { pdoApiUvEnvironmentPath } from '../lib/pdo-api-uv-env.mjs';
import {
  PDO_DEV_API_ARGS,
  PDO_DEV_READONLY_VERIFY_ARGS,
  PDO_DEV_READONLY_VERIFY_COMMAND,
  PDO_DEV_READONLY_VERIFY_FILE_ENV,
  preparePdoDevLaunch,
  pdoDevLaunchSpecs,
  dispatchPdoDevLaunch,
  readReadonlyVerificationReceipt,
  validateReadonlyVerificationReceipt,
} from '../lib/pdo-dev-launch.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(here, '..', '..');
const apiRoot = path.join(repoRoot, 'services', 'api');
const launcherPath = path.join(repoRoot, 'scripts', 'dev', 'start-pdo.mjs');
const launchModulePath = path.join(repoRoot, 'scripts', 'lib', 'pdo-dev-launch.mjs');
const launcher = await import(pathToFileURL(launcherPath).href);
const launchSource = readFileSync(launchModulePath, 'utf8');
const startSource = readFileSync(launcherPath, 'utf8');

const resolved = {
  url: 'postgresql://fixture-user:***@fixture.invalid/postgres',
  mode: 'infisical',
  safe: { projectRef: 'fixture' },
};
const fixtureEnv = {
  PATH: 'C:/fixture/bin',
  TEMP: 'C:/fixture/temp',
  USERPROFILE: 'C:/fixture/user',
  UV_PROJECT_ENVIRONMENT: 'C:/fixture/uv-env',
  PDO_SESSION_TOKEN: 'fixture-session-token',
  PDO_INTERNAL_OPEN: '0',
  PDO_DEV_DATABASE_SOURCE: 'infisical',
  INFISICAL_TOKEN: 'fixture-token',
  PDO_DEV_INFISICAL_CLIENT_SECRET: 'fixture-secret',
  SOPS_AGE_KEY_FILE: 'fixture-age',
  PDO_DEV_DATABASE_URL: 'ambient-should-strip',
  PDO_DEV_DATABASE_READONLY_VERIFY_FILE: 'C:/inherited/pre-existing-verify.json',
  PDO_DEV_DATABASE_IDENTITY_VERIFY_FILE: 'C:/inherited/old-verify.json',
  LOGFIRE_ENABLED: 'false',
  OTEL_TRACES_EXPORTER: 'jsonl',
  OTEL_EXPORTER_OTLP_ENDPOINT: 'http://127.0.0.1:8838/v1/traces',
  OTEL_SERVICE_NAME: 'pdo-api-fixture',
};

function resolverReturning(value = resolved, calls = []) {
  return async ({ env }) => {
    calls.push({ kind: 'resolve', env });
    return value;
  };
}

function flush() {
  return new Promise((resolve) => setImmediate(resolve));
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

function startOccupiedServer() {
  return new Promise((resolve, reject) => {
    const server = createServer((socket) => socket.end());
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

function canConnect(port) {
  return new Promise((resolve) => {
    const socket = connect({ port, host: '127.0.0.1' });
    const done = (value) => {
      socket.destroy();
      resolve(value);
    };
    socket.once('connect', () => done(true));
    socket.once('error', () => done(false));
  });
}

test('preparePdoDevLaunch full resolves source before port preflight and builds exact sanitized env/safe metadata', async () => {
  const calls = [];
  const portCalls = [];
  const prepared = await preparePdoDevLaunch({
    env: fixtureEnv,
    launchMode: 'full',
    deps: {
      resolveOrdinaryDevDatabase: async (args) => {
        calls.push('resolve');
        assert.equal(args.env, fixtureEnv);
        return resolved;
      },
      assertPdoLaunchPortsFree: async (required) => {
        calls.push('ports');
        portCalls.push(required);
      },
    },
  });
  assert.deepEqual(calls, ['resolve', 'ports']);
  assert.deepEqual(portCalls, [[8800, 8840, 8841, 8842]]);
  assert.equal(prepared.launchMode, 'full');
  assert.deepEqual(prepared.resolved, resolved);
  assert.equal(prepared.ports.api, 8840);
  assert.equal(prepared.ports.mcpHttp, 8841);
  assert.equal(prepared.ports.mcpSse, 8842);
  assert.equal(prepared.ports.web, 8800);
  assert.equal(prepared.childEnv.PDO_DATABASE_URL, resolved.url);
  assert.equal(prepared.childEnv.PDO_DATABASE_MODE, 'postgres');
  assert.equal(prepared.childEnv.UV_PROJECT_ENVIRONMENT, 'C:/fixture/uv-env');
  assert.equal(prepared.childEnv.PDO_SESSION_TOKEN, 'fixture-session-token');
  assert.equal(prepared.childEnv.PATH, 'C:/fixture/bin');
  assert.equal(prepared.childEnv.TEMP, 'C:/fixture/temp');
  for (const key of [
    'PDO_DEV_DATABASE_SOURCE', 'INFISICAL_TOKEN', 'PDO_DEV_INFISICAL_CLIENT_SECRET',
    'SOPS_AGE_KEY_FILE', 'PDO_DEV_DATABASE_URL',
    'PDO_DEV_DATABASE_READONLY_VERIFY_FILE', 'PDO_DEV_DATABASE_IDENTITY_VERIFY_FILE',
  ]) {
    assert.equal(Object.hasOwn(prepared.childEnv, key), false, `full childEnv should not include ${key}`);
  }
  const safeText = JSON.stringify(prepared.safe);
  for (const marker of ['fixture-user', '***', 'fixture-secret', 'fixture-token', 'fixture-session-token', 'ambient-should-strip']) {
    assert.equal(safeText.includes(marker), false, `safe metadata leaked ${marker}`);
  }
  assert.equal(prepared.safe.source, 'infisical');
  assert.equal(prepared.safe.launchMode, 'full');
  assert.equal(prepared.safe.token_source, 'environment');
});

test('preparePdoDevLaunch api-only uses exactly api/mcp ports and injects only listener overrides', async () => {
  const portCalls = [];
  const customPorts = { api: 18840, mcpHttp: 18841, mcpSse: 18842 };
  const prepared = await preparePdoDevLaunch({
    env: fixtureEnv,
    launchMode: 'api-only',
    ports: customPorts,
    deps: {
      resolveOrdinaryDevDatabase: resolverReturning(),
      assertPdoLaunchPortsFree: async (required) => portCalls.push(required),
    },
  });
  assert.deepEqual(portCalls, [[18840, 18841, 18842]]);
  assert.deepEqual(prepared.ports, customPorts);
  assert.equal(prepared.childEnv.PDO_HOST, '127.0.0.1');
  assert.equal(prepared.childEnv.PDO_PORT, '18840');
  assert.equal(prepared.childEnv.PDO_MCP_HTTP_PORT, '18841');
  assert.equal(prepared.childEnv.PDO_MCP_SSE_PORT, '18842');
  assert.equal(Object.hasOwn(prepared.childEnv, 'PDO_WEB_PORT'), false);
});

test('source failure and missing database reject before port preflight/spawn; invalid modes/ports fail closed', async () => {
  let portCalls = 0;
  let spawnCalls = 0;
  const factories = {
    startApi: () => { spawnCalls += 1; return {}; },
    waitForApiReady: async () => {},
    startWeb: () => { spawnCalls += 1; return {}; },
  };
  await assert.rejects(
    () => launcher.runPdoDev({
      env: fixtureEnv,
      deps: {
        resolveOrdinaryDevDatabase: async () => { throw new Error('vault_unavailable'); },
        assertPdoLaunchPortsFree: async () => { portCalls += 1; },
        factories,
      },
    }),
    /vault_unavailable/,
  );
  assert.equal(portCalls, 0);
  assert.equal(spawnCalls, 0);

  let missingPortCalls = 0;
  await assert.rejects(
    () => launcher.runPdoDev({
      env: {},
      deps: {
        resolveOrdinaryDevDatabase: async () => ({ url: '', mode: 'env' }),
        assertPdoLaunchPortsFree: async () => { missingPortCalls += 1; },
        factories,
      },
    }),
    error => error.message === 'PDO dev runtime requires Postgres identity storage. Start with `pnpm run dev` so the SOPS Supabase wrapper can provide PDO_DATABASE_URL, or set PDO_DATABASE_URL/PDO_DEV_DATABASE_URL before running `pnpm run dev:runtime`.',
  );
  assert.equal(missingPortCalls, 0);
  assert.equal(spawnCalls, 0);

  await assert.rejects(
    () => preparePdoDevLaunch({ env: fixtureEnv, launchMode: 'bogus', deps: { resolveOrdinaryDevDatabase: resolverReturning() } }),
    /dev_launch_mode_invalid/,
  );
  await assert.rejects(
    () => preparePdoDevLaunch({
      env: fixtureEnv,
      launchMode: 'api-only',
      deps: { resolveOrdinaryDevDatabase: resolverReturning(), assertPdoLaunchPortsFree: async () => {} },
    }),
    /dev_port_configuration_invalid/,
  );
});

test('normal launcher dispatch starts API, waits for readiness, then starts web with exact specs/env', async () => {
  const calls = [];
  let releaseReady;
  let rejectReady;
  const ready = new Promise((resolve, reject) => { releaseReady = resolve; rejectReady = reject; });
  const apiChild = { pid: 111, marker: 'api' };
  const webChild = { pid: 222, marker: 'web' };
  const factories = {
    startApi(prepared) {
      calls.push({ kind: 'startApi', prepared });
      return apiChild;
    },
    waitForApiReady(api, prepared) {
      calls.push({ kind: 'wait', api, prepared });
      return ready;
    },
    startWeb(prepared) {
      calls.push({ kind: 'startWeb', prepared });
      return webChild;
    },
  };
  const portCalls = [];
  const promise = launcher.runPdoDev({
    env: fixtureEnv,
    deps: {
      resolveOrdinaryDevDatabase: resolverReturning(),
      assertPdoLaunchPortsFree: async (required) => portCalls.push(required),
      factories,
      stopOwned: () => { throw new Error('should not stop'); },
    },
  });
  await flush();
  await flush();
  assert.equal(portCalls.length, 1);
  assert.deepEqual(calls.map(call => call.kind), ['startApi', 'wait']);
  const apiSpec = pdoDevLaunchSpecs(calls[0].prepared).api;
  assert.equal(calls[0].api, undefined);
  assert.equal(apiSpec.command, 'uv');
  assert.deepEqual(apiSpec.args, ['run', 'python', '-m', 'app.cli']);
  assert.equal(apiSpec.cwd, apiRoot);
  assert.deepEqual(apiSpec.args, [...PDO_DEV_API_ARGS]);
  assert.equal(calls[0].prepared.childEnv.PDO_DATABASE_URL, resolved.url);
  assert.equal(calls[0].prepared.childEnv.PDO_SESSION_TOKEN, 'fixture-session-token');
  assert.equal(calls[0].prepared.childEnv.PDO_DATABASE_MODE, 'postgres');
  for (const key of ['PDO_DEV_DATABASE_SOURCE', 'INFISICAL_TOKEN', 'PDO_DEV_INFISICAL_CLIENT_SECRET', 'SOPS_AGE_KEY_FILE', 'PDO_DEV_DATABASE_URL', 'PDO_DEV_DATABASE_READONLY_VERIFY_FILE']) {
    assert.equal(Object.hasOwn(calls[0].prepared.childEnv, key), false, `${key} should be stripped`);
  }
  assert.equal(apiSpec.args.join(' ').includes(resolved.url), false);
  assert.equal(apiSpec.args.join(' ').includes('fixture-session-token'), false);

  releaseReady();
  const result = await promise;
  assert.deepEqual(calls.map(call => call.kind), ['startApi', 'wait', 'startWeb']);
  assert.equal(result.api, apiChild);
  assert.equal(result.web, webChild);
  const webSpec = pdoDevLaunchSpecs(calls[2].prepared).web;
  assert.equal(webSpec.command, 'pnpm');
  assert.deepEqual(webSpec.args, ['--dir', 'apps/web', 'run', 'dev']);
  assert.equal(webSpec.cwd, repoRoot);
  assert.deepEqual(calls[2].prepared.childEnv, calls[0].prepared.childEnv);
  assert.equal(webSpec.args.join(' ').includes(resolved.url), false);
  assert.equal(webSpec.args.join(' ').includes('fixture-session-token'), false);
  assert.equal(rejectReady instanceof Function, true);
});

test('readiness rejection stops only owned API, never starts web, and scrubs URL/password/token from error', async () => {
  const apiChild = { pid: 333, marker: 'api' };
  const stopped = [];
  let webCalls = 0;
  const factories = {
    startApi: () => apiChild,
    waitForApiReady: async () => {
      throw new Error(`readiness failed ${resolved.url} fixture-session-token ***`);
    },
    startWeb: () => { webCalls += 1; return {}; },
  };
  await assert.rejects(
    () => launcher.runPdoDev({
      env: fixtureEnv,
      deps: {
        resolveOrdinaryDevDatabase: resolverReturning(),
        assertPdoLaunchPortsFree: async () => {},
        factories,
        stopOwned: child => stopped.push(child),
      },
    }),
    error => {
      assert.equal(error.message.includes(resolved.url), false);
      assert.equal(error.message.includes('fixture-session-token'), false);
      assert.equal(error.message.includes('***'), false);
      assert.equal(error.message.includes('[redacted-database-url]'), true);
      return true;
    },
  );
  assert.equal(webCalls, 0);
  assert.deepEqual(stopped, [apiChild]);
});

test('startWeb failure and startApi failure roll back only owned children', async () => {
  const apiChild = { pid: 444, marker: 'api' };
  const stopped = [];
  await assert.rejects(
    () => launcher.runPdoDev({
      env: fixtureEnv,
      deps: {
        resolveOrdinaryDevDatabase: resolverReturning(),
        assertPdoLaunchPortsFree: async () => {},
        factories: {
          startApi: () => apiChild,
          waitForApiReady: async () => {},
          startWeb: () => { throw new Error('web failed'); },
        },
        stopOwned: child => stopped.push(child),
      },
    }),
    /web failed/,
  );
  assert.deepEqual(stopped, [apiChild]);

  const stoppedApi = [];
  await assert.rejects(
    () => launcher.runPdoDev({
      env: fixtureEnv,
      deps: {
        resolveOrdinaryDevDatabase: resolverReturning(),
        assertPdoLaunchPortsFree: async () => {},
        factories: {
          startApi: () => { throw new Error('api failed'); },
          waitForApiReady: async () => {},
          startWeb: () => { throw new Error('must not call web'); },
        },
        stopOwned: child => stoppedApi.push(child),
      },
    }),
    /api failed/,
  );
  assert.deepEqual(stoppedApi, []);
});

test('api-only dispatch never calls web and skips readiness-independent web startup', async () => {
  const calls = [];
  const apiChild = { pid: 555 };
  const prepared = await preparePdoDevLaunch({
    env: fixtureEnv,
    launchMode: 'api-only',
    ports: { api: 18850, mcpHttp: 18851, mcpSse: 18852 },
    deps: {
      resolveOrdinaryDevDatabase: resolverReturning(),
      assertPdoLaunchPortsFree: async () => {},
    },
  });
  const result = await dispatchPdoDevLaunch({
    prepared,
    factories: {
      startApi: (value) => { calls.push({ kind: 'startApi', value }); return apiChild; },
      waitForApiReady: (api, value) => { calls.push({ kind: 'wait', api, value }); return Promise.resolve(); },
      startWeb: () => { calls.push({ kind: 'startWeb' }); return {}; },
    },
    deps: { stopOwned: () => { throw new Error('must not stop'); } },
  });
  assert.deepEqual(calls.map(call => call.kind), ['startApi', 'wait']);
  assert.equal(result.api, apiChild);
  assert.equal(result.web, undefined);
  const apiSpec = pdoDevLaunchSpecs(calls[0].value).api;
  assert.equal(apiSpec.cwd, apiRoot);
  assert.deepEqual(apiSpec.args, ['run', 'python', '-m', 'app.cli']);
});

test('occupied ephemeral web/api ports fail closed before spawn and leave the unknown listener accepting', async () => {
  for (const slot of ['web', 'api']) {
    const occupied = await startOccupiedServer();
    const occupiedPort = occupied.address().port;
    const ports = {
      web: slot === 'web' ? occupiedPort : await freePort(),
      api: slot === 'api' ? occupiedPort : await freePort(),
      mcpHttp: await freePort(),
      mcpSse: await freePort(),
    };
    let resolverCalls = 0;
    let factoryCalls = 0;
    const factories = {
      startApi: () => { factoryCalls += 1; return {}; },
      waitForApiReady: async () => { factoryCalls += 1; },
      startWeb: () => { factoryCalls += 1; return {}; },
    };
    try {
      await assert.rejects(
        () => launcher.runPdoDev({
          env: fixtureEnv,
          deps: {
            resolveOrdinaryDevDatabase: async () => { resolverCalls += 1; return resolved; },
            factories,
          },
          ports,
          launchMode: 'full',
        }),
        new RegExp(`dev_port_occupied:${occupiedPort}`),
      );
      assert.equal(resolverCalls, 1);
      assert.equal(factoryCalls, 0);
      assert.equal(occupied.listening, true);
      assert.equal(await canConnect(occupiedPort), true);
    } finally {
      await new Promise(resolve => occupied.close(resolve));
    }
  }
});

test('readonly-verify prepare strips inherited secrets/providers and emits exact minimal verification env with no port checks', async () => {
  const receiptFile = path.join(os.tmpdir(), `pdo-dev-readonly-verify-${process.pid}-${Date.now()}-${Math.random().toString(16).slice(2)}.json`);
  const readonlyEnv = {
    ...fixtureEnv,
    LOCALAPPDATA: process.env.LOCALAPPDATA ?? 'C:/fixture/LocalAppData',
    SYSTEMROOT: process.env.SYSTEMROOT ?? 'C:/Windows',
    OPENROUTER_API_KEY: 'provider-secret-marker',
    PDO_PROVIDER_CATALOG_ENABLED: 'true',
    PDO_PROVIDER_API_RUNTIME_ENABLED: 'true',
    PDO_PROVIDER_CHAT_HARNESS_ENABLED: 'true',
    PDO_MIGRATION_DATABASE_URL: 'migration-marker',
    PDO_PROD_DATABASE_URL: 'prod-marker',
    PDO_TEST_DATABASE_ADMIN_URL: 'test-admin-marker',
    SUPABASE_ACCESS_TOKEN: 'supabase-marker',
    SUPABASE_SERVICE_ROLE_KEY: 'supabase-service-marker',
    PGHOST: 'foreign-host-marker',
    PGPORT: '6543',
    PGDATABASE: 'foreign-db',
    PGUSER: 'foreign-user',
    PGPASSWORD: 'pg-password-marker',
    PGSSLMODE: 'require',
    PGCHANNELBINDING: 'prefer',
    PGOPTIONS: '-c statement_timeout=1',
    PGSSLROOTCERT: 'pg-root',
    PGPASSFILE: 'pgpass',
    PGSERVICE: 'service',
    PGSERVICEFILE: 'servicefile',
    LOGFIRE_TOKEN: 'logfire-marker',
    [PDO_DEV_READONLY_VERIFY_FILE_ENV]: receiptFile,
  };
  let portCalls = 0;
  const prepared = await preparePdoDevLaunch({
    env: readonlyEnv,
    launchMode: 'readonly-verify',
    deps: {
      resolveOrdinaryDevDatabase: resolverReturning(),
      assertPdoLaunchPortsFree: async () => { portCalls += 1; },
    },
  });
  assert.equal(portCalls, 0);
  assert.equal(prepared.ports, null);
  assert.equal(prepared.launchMode, 'readonly-verify');
  assert.equal(prepared.childEnv.PDO_DATABASE_URL, resolved.url);
  assert.equal(prepared.childEnv.PDO_DATABASE_MODE, 'postgres');
  assert.equal(prepared.childEnv[PDO_DEV_READONLY_VERIFY_FILE_ENV], receiptFile);
  assert.equal(prepared.childEnv.UV_PROJECT_ENVIRONMENT, pdoApiUvEnvironmentPath());
  assert.equal(prepared.childEnv.PYTHONDONTWRITEBYTECODE, '1');
  assert.equal(prepared.childEnv.LOGFIRE_ENABLED, 'false');
  assert.equal(prepared.childEnv.OTEL_SDK_DISABLED, 'true');
  assert.equal(prepared.childEnv.PATH, 'C:/fixture/bin');
  assert.equal(prepared.childEnv.TEMP, 'C:/fixture/temp');
  assert.equal(prepared.childEnv.USERPROFILE, 'C:/fixture/user');
  assert.equal(prepared.childEnv.LOCALAPPDATA, readonlyEnv.LOCALAPPDATA);
  for (const key of [
    'PDO_DEV_DATABASE_SOURCE', 'PDO_DEV_DATABASE_URL', 'INFISICAL_TOKEN',
    'PDO_DEV_INFISICAL_CLIENT_SECRET', 'SOPS_AGE_KEY_FILE', 'PDO_SESSION_TOKEN',
    'LOGFIRE_TOKEN', 'OPENROUTER_API_KEY', 'PDO_PROVIDER_CATALOG_ENABLED',
    'PDO_PROVIDER_API_RUNTIME_ENABLED', 'PDO_PROVIDER_CHAT_HARNESS_ENABLED',
    'PDO_MIGRATION_DATABASE_URL', 'PDO_PROD_DATABASE_URL', 'PDO_TEST_DATABASE_ADMIN_URL',
    'SUPABASE_ACCESS_TOKEN', 'SUPABASE_SERVICE_ROLE_KEY',
    'PGHOST', 'PGPORT', 'PGDATABASE', 'PGUSER', 'PGPASSWORD', 'PGSSLMODE',
    'PGCHANNELBINDING', 'PGOPTIONS', 'PGSSLROOTCERT', 'PGPASSFILE', 'PGSERVICE', 'PGSERVICEFILE',
    'PDO_DEV_DATABASE_IDENTITY_VERIFY_FILE',
  ]) {
    assert.equal(Object.hasOwn(prepared.childEnv, key), false, `readonly childEnv should not include ${key}`);
  }
  assert.equal(/provider-secret-marker|fixture-secret|fixture-token|pg-password-marker|migration-marker|prod-marker|supabase-marker|logfire-marker/.test(JSON.stringify(prepared.childEnv)), false);
  assert.equal(JSON.stringify(prepared.safe).includes(resolved.url), false);

  for (const badEnv of [
    { ...readonlyEnv, [PDO_DEV_READONLY_VERIFY_FILE_ENV]: 'relative/receipt.json' },
    { ...readonlyEnv, [PDO_DEV_READONLY_VERIFY_FILE_ENV]: `${receiptFile}\n` },
    { ...readonlyEnv, [PDO_DEV_READONLY_VERIFY_FILE_ENV]: '' },
    { ...readonlyEnv, [PDO_DEV_READONLY_VERIFY_FILE_ENV]: path.join(repoRoot, 'scripts', 'dev', 'start-pdo.mjs') },
  ]) {
    await assert.rejects(
      () => preparePdoDevLaunch({
        env: badEnv,
        launchMode: 'readonly-verify',
        deps: {
          resolveOrdinaryDevDatabase: resolverReturning(),
          assertPdoLaunchPortsFree: async () => { throw new Error('must not check ports'); },
        },
      }),
      error => error.message === 'dev_readonly_verify_receipt_invalid',
    );
  }
  const overrideReceipt = path.join(os.tmpdir(), `pdo-dev-override-${process.pid}-${Date.now()}.json`);
  const preparedOverride = await preparePdoDevLaunch({
    env: readonlyEnv,
    launchMode: 'readonly-verify',
    deps: {
      resolveOrdinaryDevDatabase: resolverReturning(),
      verificationReceiptFile: overrideReceipt,
    },
  });
  assert.equal(preparedOverride.childEnv[PDO_DEV_READONLY_VERIFY_FILE_ENV], overrideReceipt);
});

test('readonly-verify dispatch/runner calls exactly one verification child, uses pinned uv args, and cleans owned only', async () => {
  const receiptFile = path.join(os.tmpdir(), `pdo-dev-readonly-dispatch-${process.pid}-${Date.now()}-${Math.random().toString(16).slice(2)}.json`);
  const readonlyEnv = {
    PATH: 'C:/fixture/bin',
    TEMP: 'C:/fixture/temp',
    USERPROFILE: 'C:/fixture/user',
    PDO_DEV_DATABASE_SOURCE: 'infisical',
    PDO_DEV_DATABASE_READONLY_VERIFY_FILE: receiptFile,
  };
  const calls = [];
  const fakeVerify = { pid: 666, marker: 'verification-child' };
  const factories = {
    startReadonlyVerification(prepared) {
      calls.push({ kind: 'start', prepared });
      return fakeVerify;
    },
    waitForReadonlyVerification(child, prepared) {
      calls.push({ kind: 'wait', child, prepared });
    },
    startApi: () => { throw new Error('must not start api'); },
    waitForApiReady: () => { throw new Error('must not wait api'); },
    startWeb: () => { throw new Error('must not start web'); },
  };
  const stopped = [];
  const result = await launcher.runPdoDev({
    env: readonlyEnv,
    launchMode: 'readonly-verify',
    deps: {
      resolveOrdinaryDevDatabase: resolverReturning(),
      assertPdoLaunchPortsFree: async () => { throw new Error('readonly-verify must not check ports'); },
      factories,
      stopOwned: child => stopped.push(child),
    },
  });
  assert.deepEqual(calls.map(call => call.kind), ['start', 'wait']);
  assert.equal(result.verification, fakeVerify);
  const verifySpec = pdoDevLaunchSpecs(calls[0].prepared).readonlyVerify;
  assert.equal(verifySpec.command, 'uv');
  assert.deepEqual(verifySpec.args, ['run', '--no-sync', '--frozen', 'python', '-m', 'app.cli']);
  assert.deepEqual(verifySpec.args, [...PDO_DEV_READONLY_VERIFY_ARGS]);
  assert.equal(verifySpec.cwd, apiRoot);
  assert.equal(verifySpec.env, calls[0].prepared.childEnv);
  assert.equal(calls[0].prepared.ports, null);
  assert.deepEqual(stopped, []);

  const prepared = await preparePdoDevLaunch({
    env: readonlyEnv,
    launchMode: 'readonly-verify',
    deps: { resolveOrdinaryDevDatabase: resolverReturning() },
  });
  const specs = pdoDevLaunchSpecs(prepared);
  assert.equal(specs.readonlyVerify.command, 'uv');
  assert.deepEqual(specs.readonlyVerify.args, ['run', '--no-sync', '--frozen', 'python', '-m', 'app.cli']);
  assert.equal(specs.readonlyVerify.cwd, apiRoot);
  assert.equal(specs.api.command, 'uv');
  assert.deepEqual(specs.api.args, ['run', 'python', '-m', 'app.cli']);
  assert.equal(specs.api.cwd, apiRoot);
  assert.equal(specs.web.command, 'pnpm');
  assert.deepEqual(specs.web.args, ['--dir', 'apps/web', 'run', 'dev']);
  assert.equal(specs.web.cwd, repoRoot);

  const stoppedOnFailure = [];
  await assert.rejects(
    () => dispatchPdoDevLaunch({
      prepared,
      factories: {
        startReadonlyVerification: () => fakeVerify,
        waitForReadonlyVerification: async () => {
          throw new Error(`verification failed ${resolved.url}`);
        },
      },
      deps: { stopOwned: child => stoppedOnFailure.push(child) },
    }),
    error => !error.message.includes(resolved.url) && !error.message.includes('***'),
  );
  assert.deepEqual(stoppedOnFailure, [fakeVerify]);
});

test('readonly-verify receipt validation accepts only exact v5 success and rejects missing/invalid/contradictory/failure receipts', () => {
  const success = {
    ok: true,
    failure_class: null,
    client_ssl_in_use: true,
    current_user: 'pdo_dev_app',
    session_user: 'pdo_dev_app',
    database: 'postgres',
    transaction_read_only: 'on',
    application_query: 'ok',
    health: {
      status: 200,
      ok: true,
      service: 'pdo-api',
      database_ready: true,
      database_mode: 'postgres',
    },
  };
  assert.deepEqual(validateReadonlyVerificationReceipt(success), success);
  assert.deepEqual(validateReadonlyVerificationReceipt(JSON.parse(JSON.stringify(success))), success);
  const raw = JSON.stringify(success);
  assert.deepEqual(readReadonlyVerificationReceipt('C:/owned-temp/receipt.json', { readFileSync: () => Buffer.from(raw) }), success);
  for (const invalid of [
    null,
    [],
    'string',
    {},
    { ok: false, failure_class: 'target_rejected' },
    { ...success, extra: 'value' },
    { ...success, ok: false },
    { ...success, failure_class: 'target_rejected' },
    { ...success, client_ssl_in_use: false },
    { ...success, current_user: 'pdo_dev_app.sziabjtbrpduyuydcfog' },
    { ...success, session_user: 'other' },
    { ...success, database: 'pdo' },
    { ...success, transaction_read_only: 'off' },
    { ...success, application_query: 'failed' },
    { ...success, health: { ...success.health, status: 503 } },
    { ...success, health: { ...success.health, ok: false } },
    { ...success, health: { ...success.health, service: 'other' } },
    { ...success, health: { ...success.health, database_ready: false } },
    { ...success, health: { ...success.health, database_mode: 'sqlite' } },
    { ...success, health: { ...success.health, extra: true } },
  ]) {
    if (invalid && invalid.ok === false && invalid.failure_class === 'target_rejected' && Object.keys(invalid).length === 2) {
      assert.throws(
        () => validateReadonlyVerificationReceipt(invalid),
        error => error.code === 'dev_readonly_verify_failed:target_rejected',
      );
    } else {
      assert.throws(
        () => validateReadonlyVerificationReceipt(invalid),
        error => error.message === 'dev_readonly_verify_receipt_invalid',
      );
    }
  }
  for (const [reader, expected] of [
    [() => { throw new Error('missing'); }, 'dev_readonly_verify_receipt_invalid'],
    [() => Buffer.from('not-json'), 'dev_readonly_verify_receipt_invalid'],
    [() => Buffer.from(JSON.stringify({ ok: false, failure_class: 'tls_rejected' })), 'dev_readonly_verify_failed:tls_rejected'],
  ]) {
    assert.throws(
      () => readReadonlyVerificationReceipt('C:/owned-temp/receipt.json', { readFileSync: reader }),
      error => (expected === 'dev_readonly_verify_receipt_invalid'
        ? error.message === expected
        : error.code === expected),
    );
  }
  assert.throws(() => readReadonlyVerificationReceipt('relative.json', { readFileSync: () => Buffer.from(raw) }), /dev_readonly_verify_receipt_invalid/);
});

test('launcher sources share the exact v5 readonly-verify interface and never reference the operator helper', () => {
  assert.deepEqual(PDO_DEV_READONLY_VERIFY_ARGS, ['run', '--no-sync', '--frozen', 'python', '-m', 'app.cli']);
  assert.equal(PDO_DEV_READONLY_VERIFY_COMMAND, 'uv run --no-sync --frozen python -m app.cli');
  assert.equal(PDO_DEV_READONLY_VERIFY_FILE_ENV, 'PDO_DEV_DATABASE_READONLY_VERIFY_FILE');
  assert.match(launchSource, /PDO_DEV_DATABASE_READONLY_VERIFY_FILE/);
  assert.match(launchSource, /launchMode === 'readonly-verify'/);
  assert.match(launchSource, /uv run --no-sync --frozen python -m app\.cli/);
  assert.match(startSource, /preparePdoDevLaunch/);
  assert.match(startSource, /dispatchPdoDevLaunch/);
  assert.match(startSource, /export async function runPdoDev/);
  assert.match(startSource, /directInvocation/);
  for (const source of [launchSource, startSource]) {
    assert.doesNotMatch(source, /pdo-vault-forward/);
    assert.doesNotMatch(source, /infisical-dev[\\/]operator/);
    assert.doesNotMatch(source, /24811/);
  }
});
