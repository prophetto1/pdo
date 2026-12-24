#!/usr/bin/env node
/**
 * Probe the PDO local stack. Ready means the declared health check passes.
 * Starts go through the machine-owned PDO Localhost Delivery task.
 */
import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

export const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '../..')
export const manifestPath = join(repoRoot, 'scripts', 'dev', 'local-stack-manifest.json')

export function loadManifest() {
  return JSON.parse(readFileSync(manifestPath, 'utf8'))
}

export const MANIFEST = loadManifest()
export const SERVICES = MANIFEST.services
export const deliveryTask = MANIFEST.deliveryTask

export function getService(id) {
  const service = SERVICES.find((entry) => entry.id === id)
  if (!service) throw new Error(`manifest is missing service ${id}`)
  return service
}

export function startOrder(services = SERVICES) {
  const remaining = new Map(services.map((service) => [service.id, service]))
  const ordered = []
  while (remaining.size > 0) {
    const ready = [...remaining.values()].filter((service) =>
      (service.dependsOn ?? []).every((dep) => ordered.some((item) => item.id === dep)),
    )
    if (ready.length === 0) {
      throw new Error('manifest has a dependency cycle or missing dependsOn id')
    }
    ready.sort((a, b) => services.indexOf(a) - services.indexOf(b))
    for (const service of ready) {
      ordered.push(service)
      remaining.delete(service.id)
    }
  }
  return ordered
}

export function portHasListener(port) {
  try {
    const raw = execFileSync(
      'powershell.exe',
      [
        '-NoProfile',
        '-Command',
        `(Get-NetTCPConnection -LocalPort ${port} -State Listen -ErrorAction SilentlyContinue | Measure-Object).Count`,
      ],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] },
    ).trim()
    return Number.parseInt(raw, 10) > 0
  } catch {
    return false
  }
}

async function fetchJson(url, timeoutMs = 4_000) {
  const response = await fetch(url, {
    method: 'GET',
    redirect: 'manual',
    signal: AbortSignal.timeout(timeoutMs),
  })
  let body = null
  try {
    body = await response.json()
  } catch {
    body = null
  }
  return { status: response.status, body }
}

function jsonMatches(body, expected) {
  if (!expected) return true
  return Object.entries(expected).every(([key, value]) => body?.[key] === value)
}

export async function probeHealth(health) {
  if (!health?.type) return false
  try {
    if (health.type === 'listen') return portHasListener(health.port)
    if (health.type === 'http') {
      const response = await fetch(health.url, {
        method: 'GET',
        redirect: 'manual',
        signal: AbortSignal.timeout(health.timeoutMs ?? 4_000),
      })
      return response.status === (health.expectStatus ?? 200)
    }
    if (health.type === 'http-json') {
      const { status, body } = await fetchJson(health.url, health.timeoutMs ?? 4_000)
      return status === (health.expectStatus ?? 200) && jsonMatches(body, health.expectJson)
    }
    return false
  } catch {
    return false
  }
}

export async function probeService(serviceOrId) {
  const service = typeof serviceOrId === 'string' ? getService(serviceOrId) : serviceOrId
  return probeHealth(service.health)
}

export async function probeAll() {
  const result = {}
  for (const service of SERVICES) {
    result[service.id] = await probeService(service)
  }
  return result
}

export function formatStatusTable(probe) {
  return SERVICES.map((service) => {
    const ok = Boolean(probe[service.id])
    return `${ok ? 'READY' : 'DOWN '}  ${service.port}  ${service.name}`
  }).join('\n')
}

export function sleep(ms) {
  return new Promise((resolveSleep) => setTimeout(resolveSleep, ms))
}

export async function waitUntil(check, timeoutMs, pollMs = 1_000) {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    if (await check()) return true
    await sleep(pollMs)
  }
  return false
}

export function deliveryTaskState() {
  try {
    const raw = execFileSync(
      'powershell.exe',
      [
        '-NoProfile',
        '-Command',
        `(Get-ScheduledTask -TaskName '${deliveryTask.replace(/'/g, "''")}' -ErrorAction SilentlyContinue).State`,
      ],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] },
    ).trim()
    return raw || 'Missing'
  } catch {
    return 'Missing'
  }
}

export function startDeliveryTask() {
  execFileSync(
    'powershell.exe',
    [
      '-NoProfile',
      '-Command',
      `Start-ScheduledTask -TaskName '${deliveryTask.replace(/'/g, "''")}'`,
    ],
    { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] },
  )
}
