import { execFileSync } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'

const app = 'pdo-leg10bench-api'
const organizationId = 'yw2NK09lG62eytyo75jV2OwzbVTBDgaOg'
const volumeName = 'pdo_projects'
const region = 'iad'
const destination = '/var/lib/pdo'

export function verifyProductionApp(status, secrets) {
  if (status.Name !== app || status.Organization?.ID !== organizationId) {
    throw new Error('The deployment credential does not resolve the PDO app in Leg Ten Bench.')
  }
  const names = new Set(secrets.map(secret => secret.name))
  for (const required of ['PDO_DATABASE_URL', 'PDO_MIGRATION_DATABASE_URL', 'PDO_SESSION_TOKEN']) {
    if (!names.has(required)) throw new Error('Missing Fly app secret ' + required)
  }
}

export function verifyProductionMachine(volumes, machines, expectedVolume, image) {
  const candidates = volumes.filter(volume => volume.name === volumeName && volume.state !== 'destroyed')
  const volume = candidates[0]
  if (candidates.length !== 1 || volume.region !== region || volume.state !== 'created' || !volume.id) {
    throw new Error('Expected one provisioned pdo_projects volume in IAD.')
  }
  if (expectedVolume && volume.id !== expectedVolume) throw new Error('The project volume changed during release.')

  const active = machines.filter(machine => machine.state !== 'destroyed')
  if (!active.length && !image && !volume.attached_machine_id) return volume.id
  if (active.length !== 1) throw new Error('Expected exactly one PDO API Machine.')
  const machine = active[0]
  const mounts = machine.config?.mounts || []
  if (machine.region !== region || machine.config?.metadata?.fly_process_group !== 'app' ||
      volume.attached_machine_id !== machine.id || !mounts.some(mount =>
        mount.path === destination && mount.volume === volume.id
      )) throw new Error('The API Machine must own the provisioned IAD project volume at ' + destination)
  if (image) {
    const digest = machine.image_ref?.digest
    if (!/^sha256:[0-9a-f]{64}$/.test(digest) || image !== 'registry.fly.io/' + app + '@' + digest) {
      throw new Error('The running Machine image differs from the built production digest.')
    }
    if (machine.cordoned || !['started', 'stopped'].includes(machine.state)) {
      throw new Error('The API Machine is not ready for Fly Proxy routing.')
    }
  }
  return volume.id
}

function flyJson(...args) {
  const result = execFileSync('flyctl', [...args, '--app', app, '--json'], {
    encoding: 'utf8', timeout: 60_000, stdio: ['ignore', 'pipe', 'inherit'],
  })
  return JSON.parse(result)
}

async function main([phase, volume, image]) {
  if (!process.env.FLY_API_TOKEN) throw new Error('The dedicated PDO production deploy token is required.')
  if (phase === 'before') {
    verifyProductionApp(flyJson('status'), flyJson('secrets', 'list'))
    // The caller carries this exact volume ID across deployment, including the first release.
    console.log(verifyProductionMachine(flyJson('volumes', 'list'), flyJson('machines', 'list')))
    return
  }
  if (phase !== 'after' || !volume || !image) throw new Error('Expected after, the original volume ID and the immutable image.')
  for (let attempt = 1; ; attempt++) {
    try {
      verifyProductionMachine(flyJson('volumes', 'list'), flyJson('machines', 'list'), volume, image)
      console.log('Verified the PDO Machine image and its persistent project volume.')
      return
    } catch (error) {
      if (attempt === 15) throw error
      await delay(4000)
    }
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    await main(process.argv.slice(2))
  } catch (error) {
    console.error(error.message)
    process.exitCode = 1
  }
}
