#!/usr/bin/env node
import { spawn, spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { pdoApiUvEnvironmentPath } from '../lib/pdo-api-uv-env.mjs';
import { PDO_PORTS, localApiUrl, localOtelHttpTracesUrl } from '../lib/pdo-dev-ports.mjs';
import { startApiBeforeWeb } from '../lib/pdo-dev-startup.mjs';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const apiRoot = path.join(repoRoot, 'services', 'api');
const tokenFromEnv = (process.env.PDO_SESSION_TOKEN ?? '').trim();
const sessionToken = tokenFromEnv || randomBytes(32).toString('hex');
const tokenSource = tokenFromEnv ? 'environment' : 'generated in-memory';
const databaseUrl = (
  process.env.PDO_DATABASE_URL ??
  process.env.PDO_DEV_DATABASE_URL ??
  ''
).trim();
const children = new Set();
const API_READY_TIMEOUT_MS = 180_000;
const API_READY_POLL_MS = 250;

if (!databaseUrl) {
  console.error(
    'PDO dev runtime requires Postgres identity storage. Start with `pnpm run dev` so the SOPS Supabase wrapper can provide PDO_DATABASE_URL, or set PDO_DATABASE_URL/PDO_DEV_DATABASE_URL before running `pnpm run dev:runtime`.',
  );
  process.exit(1);
}

logEvent('pdo.runtime.dev_start', {
  component: 'dev-orchestrator',
  token_source: tokenSource,
  has_token: true,
  database_mode: 'postgres',
  internal_open: (process.env.PDO_INTERNAL_OPEN ?? '0').trim() || '0',
  ports: PDO_PORTS,
});

const childEnv = {
  ...process.env,
  UV_PROJECT_ENVIRONMENT: pdoApiUvEnvironmentPath(),
  PDO_SESSION_TOKEN: sessionToken,
  // PDO internal room: skip login; auto-mint the loopback owner (loopback only).
  PDO_INTERNAL_OPEN:
    (process.env.PDO_INTERNAL_OPEN ?? '').trim() || '0',
  PDO_DATABASE_MODE: 'postgres',
  PDO_DATABASE_URL: databaseUrl,
  LOGFIRE_ENABLED:
    (process.env.LOGFIRE_ENABLED ?? '').trim() ||
    ((process.env.LOGFIRE_TOKEN ?? '').trim() ? 'true' : 'false'),
  OTEL_TRACES_EXPORTER: (process.env.OTEL_TRACES_EXPORTER ?? '').trim() || 'otlp',
  OTEL_EXPORTER_OTLP_ENDPOINT:
    (process.env.OTEL_EXPORTER_OTLP_ENDPOINT ?? '').trim() || localOtelHttpTracesUrl(),
  OTEL_SERVICE_NAME: (process.env.OTEL_SERVICE_NAME ?? '').trim() || 'pdo-api',
};

process.on('SIGINT', () => shutdown(130));
process.on('SIGTERM', () => shutdown(143));

let api;
let web;
try {
  ({ api, web } = await startApiBeforeWeb({
    startApi: () =>
      startChild('api', 'uv', ['run', 'python', '-m', 'app.cli'], apiRoot, childEnv),
    waitForApiReady: (apiChild) =>
      waitForApiReadiness(apiChild, localApiUrl('/healthz')),
    startWeb: () =>
      startChild(
        'web',
        'pnpm',
        ['--dir', 'apps/web', 'run', 'dev'],
        repoRoot,
        childEnv,
      ),
  }));
} catch (error) {
  const reason = error instanceof Error ? error.message : String(error);
  console.error(`[api] readiness failed: ${reason}`);
  shutdown(1);
}

function startChild(label, command, args, cwd, env) {
  const child = spawn(command, args, {
    cwd,
    env,
    shell: process.platform === 'win32',
    windowsHide: true,
    stdio: ['inherit', 'pipe', 'pipe'],
  });
  children.add(child);

  child.stdout.on('data', (data) => writeRedacted(process.stdout, label, data));
  child.stderr.on('data', (data) => writeRedacted(process.stderr, label, data));
  child.on('exit', (code, signal) => {
    children.delete(child);
    const exitCode = typeof code === 'number' ? code : signal ? 1 : 0;
    if (children.size > 0) {
      console.error(`[${label}] exited; stopping PDO runtime`);
      shutdown(exitCode || 1);
    }
  });
  child.on('error', (error) => {
    console.error(`[${label}] failed to start: ${error.message}`);
    shutdown(1);
  });

  return child;
}

async function waitForApiReadiness(child, url) {
  const deadline = Date.now() + API_READY_TIMEOUT_MS;
  let lastFailure = 'API has not accepted a health request';

  while (Date.now() < deadline) {
    if (child.exitCode !== null || child.signalCode !== null) {
      throw new Error(
        `API process exited before readiness (code=${child.exitCode ?? 'none'}, signal=${child.signalCode ?? 'none'})`,
      );
    }

    try {
      const response = await fetch(url, {
        cache: 'no-store',
        signal: AbortSignal.timeout(2_500),
      });
      if (response.ok) {
        const payload = await response.json().catch(() => null);
        if (payload?.ok === true && payload?.database_ready === true) {
          logEvent('pdo.runtime.api_ready', { component: 'dev-orchestrator', url });
          return;
        }
        lastFailure = 'health response did not confirm database readiness';
      } else {
        lastFailure = `health endpoint returned HTTP ${response.status}`;
      }
    } catch (error) {
      lastFailure = error instanceof Error ? error.message : String(error);
    }

    await delay(API_READY_POLL_MS);
  }

  throw new Error(`API did not become ready at ${url}: ${lastFailure}`);
}

function delay(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

function shutdown(code) {
  for (const child of children) {
    killProcessTree(child);
  }
  process.exit(code);
}

function killProcessTree(child) {
  if (child.killed || typeof child.pid !== 'number') {
    return;
  }

  if (process.platform === 'win32') {
    spawnSync('taskkill.exe', ['/PID', String(child.pid), '/T', '/F'], {
      windowsHide: true,
      stdio: 'ignore',
    });
    return;
  }

  child.kill();
}

function writeRedacted(stream, label, data) {
  const text = String(data).replaceAll(sessionToken, '[redacted-session-token]');
  for (const line of text.split(/\r?\n/)) {
    if (line.length > 0) {
      stream.write(`[${label}] ${line}\n`);
    }
  }
}

function logEvent(event, fields) {
  console.log(JSON.stringify({ event, ...fields }));
}

void api;
void web;
