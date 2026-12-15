import assert from 'node:assert/strict'
import test from 'node:test'

import { organizationProjectScopeForPathAndAccount } from './workspace-path.ts'

const accountScope = {
  organizationPublicId: 'org-account',
  projectPublicId: 'project-account',
}

test('a fully scoped path remains an atomic organization/project pair', () => {
  assert.deepEqual(
    organizationProjectScopeForPathAndAccount('/o/org-path/p/project-path/agents', accountScope),
    { organizationPublicId: 'org-path', projectPublicId: 'project-path' },
  )
})

test('an organization-only path may reuse the account project only for the same organization', () => {
  assert.deepEqual(
    organizationProjectScopeForPathAndAccount('/o/org-account/projects', accountScope),
    accountScope,
  )
  assert.deepEqual(
    organizationProjectScopeForPathAndAccount('/o/org-other/projects', accountScope),
    { organizationPublicId: 'org-other', projectPublicId: null },
  )
})

test('an unscoped path uses the account organization/project pair', () => {
  assert.deepEqual(
    organizationProjectScopeForPathAndAccount('/local-environment', accountScope),
    accountScope,
  )
})
