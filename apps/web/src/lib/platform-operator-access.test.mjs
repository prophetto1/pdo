import assert from 'node:assert/strict'
import test from 'node:test'

import {
  normalizePrincipalEmail,
  platformOperatorAccessForPrincipal,
} from './platform-operator-access.ts'

test('normalizes the authenticated principal for cache and authority comparisons', () => {
  assert.equal(normalizePrincipalEmail('  Owner@Example.COM '), 'owner@example.com')
  assert.equal(normalizePrincipalEmail(null), '')
})

test('accepts only the exact platform-operator claim for the current principal', () => {
  const valid = {
    allowed: true,
    email: 'Owner@Example.com',
    scope: 'local-runtime',
  }

  assert.deepEqual(
    platformOperatorAccessForPrincipal(valid, 'owner@example.COM'),
    valid,
  )
  assert.deepEqual(
    platformOperatorAccessForPrincipal({ ...valid, scope: 'platform-operator' }, 'owner@example.COM'),
    valid,
  )
  assert.equal(platformOperatorAccessForPrincipal(valid, 'other@example.com'), null)
  assert.equal(platformOperatorAccessForPrincipal({ ...valid, allowed: false }, valid.email), null)
  assert.equal(platformOperatorAccessForPrincipal({ ...valid, scope: 'organization-admin' }, valid.email), null)
  assert.equal(platformOperatorAccessForPrincipal({ allowed: true }, valid.email), null)
  assert.equal(platformOperatorAccessForPrincipal('allowed', valid.email), null)
})
