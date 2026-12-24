#!/usr/bin/env node
import { ensureDevStack } from './ensure-dev-stack.mjs'
import { getService, probeService } from './local-stack-services.mjs'

const service = getService('gateway')
if (await probeService(service)) {
  console.log(`${service.name} ${service.port} is ready`)
  process.exit(0)
}
process.exit(await ensureDevStack())
