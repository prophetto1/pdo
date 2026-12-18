import assert from 'node:assert/strict'
import test from 'node:test'
import { bindingContact, inventoryStatus, projectComputersStatusLabel, runtimePairingCommands, runtimeStatusLabel } from './local-runtime-status.ts'

const connected = '2026-12-07T18:00:00Z'
const seen = '2026-12-07T18:00:20Z'
const now = Date.parse('2026-12-07T18:00:40Z')
const computer = {
  status: 'active' as const, last_connected_at: connected,
  last_seen_at: seen, last_disconnected_at: null,
}

test('registration alone never indicates a live computer', () => {
  assert.equal(bindingContact({ ...computer, last_connected_at: null }, now, 60), 'waiting')
})

test('contact expires on the server deadline and a disconnect wins immediately', () => {
  assert.equal(bindingContact(computer, now, 60), 'recent')
  assert.equal(bindingContact(computer, Date.parse(seen) + 60_000, 60), 'stale')
  assert.equal(bindingContact({ ...computer, last_disconnected_at: seen }, now, 60), 'offline')
  assert.equal(bindingContact({ ...computer, last_disconnected_at: seen, last_connected_at: '2026-12-07T18:00:35Z' }, now, 60), 'recent')
  assert.equal(bindingContact({ ...computer, status: 'revoked' }, now, 60), 'revoked')
})

test('the header reflects an actual active device even when other records are revoked or offline', () => {
  assert.equal(inventoryStatus([], true), 'unpaired')
  assert.equal(inventoryStatus(['revoked'], false), 'unavailable')
  assert.equal(inventoryStatus(['revoked', 'offline', 'recent'], true), 'recent')
  assert.equal(inventoryStatus(['offline'], false), 'offline')
})

test('Threads uses plain Project computers labels while the default Local Runtime labels stay unchanged', () => {
  assert.deepEqual(projectComputersStatusLabel, {
    recent: 'Seen recently', waiting: 'Waiting for first connection', offline: 'Disconnected',
    stale: 'No recent contact', revoked: 'Access revoked', unpaired: 'No computer paired',
    unavailable: 'Pairing unavailable', checking: 'Checking', unknown: 'Status unavailable',
  })
  assert.equal(runtimeStatusLabel.recent, 'Recent contact')
  assert.equal(runtimeStatusLabel.waiting, 'Awaiting first connection')
  assert.equal(runtimeStatusLabel.unavailable, 'Setup unavailable')
})


test('pairing commands cover v1, REST v2 and mixed grants exactly', () => {
  assert.deepEqual(
    runtimePairingCommands({ grpc_target: 'grpc.pdo.test:443', protocol_version: 1 }, false),
    { primary: "pdo-local-runtime enroll --target 'grpc.pdo.test:443'", legacy: null, mode: 'grpc' },
  )
  assert.deepEqual(
    runtimePairingCommands({ runtime_base_url: 'https://pdo.example.test/runtime', runtime_protocol_version: 2 }, false),
    { primary: "pdo-local-runtime pair --base-url 'https://pdo.example.test/runtime'", legacy: null, mode: 'rest' },
  )
  assert.deepEqual(
    runtimePairingCommands({ grpc_target: 'grpc.pdo.test:443', protocol_version: 1, runtime_base_url: 'https://pdo.example.test/runtime', runtime_protocol_version: 2 }, false),
    {
      primary: "pdo-local-runtime pair --base-url 'https://pdo.example.test/runtime'",
      legacy: "pdo-local-runtime enroll --target 'grpc.pdo.test:443'",
      mode: 'mixed',
    },
  )
  assert.deepEqual(
    runtimePairingCommands({ runtime_base_url: 'http://127.0.0.1:8840', runtime_protocol_version: 2 }, true),
    { primary: "pdo-local-runtime pair --base-url 'http://127.0.0.1:8840' --allow-insecure-loopback", legacy: null, mode: 'rest' },
  )
  assert.equal(runtimePairingCommands({}, false).primary, null)
})
