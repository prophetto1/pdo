#!/usr/bin/env node
import { spawn, spawnSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { PDO_PORTS } from '../lib/pdo-dev-ports.mjs';
import {
  PDO_DEV_MISSING_DATABASE_MESSAGE,
  PDO_DEV_READONLY_VERIFY_FILE_ENV,
  dispatchPdoDevLaunch,
  pdoDevLaunchSpecs,
  preparePdoDevLaunch,
  readReadonlyVerificationReceipt,
} from '../lib/pdo-dev-launch.mjs';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const apiRoot = path.join(repoRoot, 'services', 'api');
const children = new Set();
const API_READY_TIMEOUT_MS = 180_000;
const API_READY_POLL_MS = 250;

export async function runPdoDev({ env = process.env, deps = {}, ports, launchMode = 'full' } = {}) {
  const prepared = await preparePdoDevLaunch({ env, deps, ports, launchMode });
  logEvent('pdo.runtime.dev_start', {
    component: 'dev-orchestrator',
    token_source: prepared.safe.token_source ?? 'not-applicable',
    has_token: prepared.safe.has_token === true,
    database_mode: 'postgres',
    internal_open: prepared.safe.internal_open ?? '0',
    ports: prepared.ports,
  });

  const real = createRealFactories(deps);
  const overrides = deps.factories && typeof deps.factories === 'object' ? deps.factories : {};
  const startReadonlyVerification =
    overrides.startReadonlyVerification
    ?? deps.startReadonlyVerification
    ?? real.startReadonlyVerification;
  const factories = {
    startApi: overrides.startApi ?? deps.startApi ?? real.startApi,
    waitForApiReady: overrides.waitForApiReady ?? deps.waitForApiReady ?? real.waitForApiReady,
    startWeb: overrides.startWeb ?? deps.startWeb ?? real.startWeb,
    startReadonlyVerification,
    waitForReadonlyVerification:
      overrides.waitForReadonlyVerification
      ?? deps.waitForReadonlyVerification
      ?? (startReadonlyVerification === real.startReadonlyVerification
        ? real.waitForReadonlyVerification
        : undefined),
  };
  return dispatchPdoDevLaunch({
    prepared,
    factories,
    deps: {
      ...deps,
      stopOwned: deps.stopOwned ?? killOwnedChild,
    },
  });
}

function createRealFactories(deps) {
  const spawnChild = typeof deps.startChild === 'function' ? deps.startChild : startChild;
  const readiness = typeof deps.waitForApiReadiness === 'function'
    ? deps.waitForApiReadiness
    : waitForApiReadiness;
  return {
    startApi: (prepared) => {
      const spec = pdoDevLaunchSpecs(prepared).api;
      return spawnChild('api', spec.command, spec.args, spec.cwd, prepared.childEnv);
    },
    waitForApiReady: (api, prepared) =>
      readiness(api, apiHealthUrl(prepared), prepared.childEnv.PDO_SESSION_TOKEN),
    startWeb: (prepared) => {
      const spec = pdoDevLaunchSpecs(prepared).web;
      return spawnChild('web', spec.command, spec.args, spec.cwd, prepared.childEnv);
    },
    startReadonlyVerification: (prepared) => {
      const spec = pdoDevLaunchSpecs(prepared).readonlyVerify;
      return spawnChild('verify', spec.command, spec.args, spec.cwd, prepared.childEnv);
    },
    waitForReadonlyVerification: (child, prepared) => waitForReadonlyVerificationExit(child, prepared),
  };
}

function apiHealthUrl(prepared) {
  const port = prepared?.ports?.api ?? PDO_PORTS.api;
  return `http://127.0.0.1:${port}/healthz`;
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
  const sessionToken = typeof env?.PDO_SESSION_TOKEN === 'string' ? env.PDO_SESSION_TOKEN : '';

  child.stdout.on('data', (data) => writeRedacted(process.stdout, label, data, sessionToken));
  child.stderr.on('data', (data) => writeRedacted(process.stderr, label, data, sessionToken));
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

async function waitForApiReadiness(child, url, sessionToken = '') {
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

  throw new Error(
    `API did not become ready at ${url}: ${
      sessionToken ? String(lastFailure).split(sessionToken).join('[redacted-session-token]') : lastFailure
    }`,
  );
}

function waitForReadonlyVerificationExit(child, prepared) {
  return new Promise((resolve, reject) => {
    if (!child || typeof child.once !== 'function') {
      resolve();
      return;
    }
    let settled = false;
    const finish = (code, signal) => {
      if (settled) return;
      settled = true;
      const exitCode = typeof code === 'number' ? code : signal ? 1 : 1;
      if (exitCode !== 0) {
        reject(new Error(`dev_readonly_verify_failed:${exitCode}`));
        return;
      }
      try {
        readReadonlyVerificationReceipt(prepared?.childEnv?.[PDO_DEV_READONLY_VERIFY_FILE_ENV]);
        resolve(exitCode);
      } catch (error) {
        reject(error);
      }
    };
    if (typeof child.exitCode === 'number') {
      finish(child.exitCode, child.signalCode);
      return;
    }
    child.once('exit', finish);
    child.once('error', () => {
      if (settled) return;
      settled = true;
      reject(new Error('dev_readonly_verify_failed'));
    });
  });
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

function killOwnedChild(child) {
  children.delete(child);
  killProcessTree(child);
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

function writeRedacted(stream, label, data, sessionToken) {
  const raw = String(data);
  const text = sessionToken ? raw.replaceAll(sessionToken, '[redacted-session-token]') : raw;
  for (const line of text.split(/\r?\n/)) {
    if (line.length > 0) {
      stream.write(`[${label}] ${line}\n`);
    }
  }
}

function logEvent(event, fields) {
  console.log(JSON.stringify({ event, ...fields }));
}

const directInvocation = process.argv[1]
  && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url;

if (directInvocation) {
  process.on('SIGINT', () => shutdown(130));
  process.on('SIGTERM', () => shutdown(143));
  runPdoDev().catch((error) => {
    const reason = error instanceof Error ? error.message : String(error);
    if (reason === PDO_DEV_MISSING_DATABASE_MESSAGE) {
      console.error(reason);
      process.exitCode = 1;
      return;
    }
    console.error(`[api] readiness failed: ${reason}`);
    shutdown(1);
  });
}
