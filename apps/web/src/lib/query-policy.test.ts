import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import { QUERY_POLICY } from './query-policy.ts'

describe('QUERY_POLICY invariants (do not regress)', () => {
  const branchNames = Object.keys(QUERY_POLICY) as Array<keyof typeof QUERY_POLICY>

  it('exposes the named policy branches', () => {
    assert.deepEqual(
      [...branchNames].sort(),
      ['auth', 'default', 'live', 'profile', 'settings'].sort(),
    )
  })

  it('auth branch never refetches on mount, reconnect, or window focus', () => {
    const auth = QUERY_POLICY.auth
    assert.equal(auth.refetchOnMount, false)
    assert.equal(auth.refetchOnReconnect, false)
    assert.equal(auth.refetchOnWindowFocus, false)
    assert.ok(auth.staleTime > 0)
  })

  it('profile branch follows auth-branch refetch semantics', () => {
    const profile = QUERY_POLICY.profile
    assert.equal(profile.refetchOnMount, false)
    assert.equal(profile.refetchOnWindowFocus, false)
    assert.ok(profile.staleTime > 0)
  })

  it('no branch enables window-focus refetch (cache-first shell)', () => {
    for (const name of branchNames) {
      assert.equal(
        QUERY_POLICY[name].refetchOnWindowFocus,
        false,
        `branch ${name}`,
      )
    }
  })

  it('live branch stays fresh but never uses always-refetch on mount', () => {
    const live = QUERY_POLICY.live
    assert.equal(live.staleTime, 0)
    assert.notEqual(live.refetchOnMount, 'always')
  })

  it('every branch defines full refetch semantics (no partial policies)', () => {
    for (const name of branchNames) {
      const branch = QUERY_POLICY[name]
      assert.ok(branch.gcTime > 0, `branch ${name} gcTime`)
      assert.notEqual(branch.refetchOnMount, undefined, `branch ${name} refetchOnMount`)
      assert.notEqual(branch.refetchOnReconnect, undefined, `branch ${name} refetchOnReconnect`)
      assert.notEqual(branch.refetchOnWindowFocus, undefined, `branch ${name} refetchOnWindowFocus`)
      assert.notEqual(branch.retry, undefined, `branch ${name} retry`)
    }
  })
})
