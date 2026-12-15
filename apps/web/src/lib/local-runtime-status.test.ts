import assert from 'node:assert/strict'
import test from 'node:test'
import { bindingContact, inventoryStatus } from './local-runtime-status.ts'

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
