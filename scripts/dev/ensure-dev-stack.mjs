#!/usr/bin/env node
/**
 * Ensure the PDO local stack is ready.
 * Uses the machine-owned PDO Localhost Delivery task. Does not start a second copy.
 *
 *   pnpm run dev:stack:ensure
 *   pnpm run dev:stack:status
 */
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  deliveryTask,
  deliveryTaskState,
  formatStatusTable,
  probeAll,
  startDeliveryTask,
  startOrder,
  waitUntil,
} from './local-stack-services.mjs'

async function printStatus() {
  const probe = await probeAll()
  console.log(formatStatusTable(probe))
  return Object.values(probe).every(Boolean) ? 0 : 1
}

async function allReady() {
  const probe = await probeAll()
  return Object.values(probe).every(Boolean)
}

export async function ensureDevStack() {
  if (await allReady()) {
    console.log('[ensure-dev-stack] PDO local stack is already ready')
    return printStatus()
  }

  const state = deliveryTaskState()
  if (state === 'Missing') {
    console.error(`[ensure-dev-stack] scheduled task ${deliveryTask} is missing`)
    await printStatus()
    return 1
  }

  if (state !== 'Running') {
    console.log(`[ensure-dev-stack] starting ${deliveryTask}`)
    startDeliveryTask()
  } else {
    console.log(`[ensure-dev-stack] ${deliveryTask} is already running; waiting for health`)
  }

  for (const service of startOrder()) {
    console.log(`[ensure-dev-stack] waiting for ${service.name} ${service.port}`)
  }

  if (!(await waitUntil(allReady, 180_000))) {
    console.error('[ensure-dev-stack] PDO local stack did not become ready')
    await printStatus()
    return 1
  }

  console.log('[ensure-dev-stack] all required PDO services are ready')
  return printStatus()
}

const invokedDirectly =
  Boolean(process.argv[1]) &&
  resolve(process.argv[1]) === fileURLToPath(import.meta.url)

if (invokedDirectly) {
  const statusOnly = process.argv.includes('--status')
  const code = statusOnly ? await printStatus() : await ensureDevStack()
  process.exit(code)
}
