import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import {
  createWorkspaceEditorInput,
  normalizeWorkspaceEditorPath,
  workspaceAuthorityKey,
} from './project-workspace-editor-state.ts'


const scope = {
  organizationPublicId: 'org-a',
  projectPublicId: 'project-a',
  sessionHash: 'session-a',
}


describe('project workspace editor identity', () => {
  it('normalizes repository-relative paths and rejects escapes', () => {
    assert.equal(normalizeWorkspaceEditorPath('src\\app/./main.ts'), 'src/app/main.ts')
    assert.equal(normalizeWorkspaceEditorPath('../secret.txt'), '')
    assert.equal(normalizeWorkspaceEditorPath('C:/secret.txt'), '')
    assert.equal(normalizeWorkspaceEditorPath('/secret.txt'), '')
  })

  it('binds files to their path and Changes to one session-level identity', () => {
    const authorityKey = workspaceAuthorityKey(scope)
    const file = createWorkspaceEditorInput({
      authorityKey,
      ...scope,
      resource: { kind: 'file', path: 'src/app.ts' },
    })
    const changes = createWorkspaceEditorInput({
      authorityKey,
      ...scope,
      resource: { kind: 'changes', path: 'src/app.ts' },
    })
    const nextChangesSelection = createWorkspaceEditorInput({
      authorityKey,
      ...scope,
      resource: { kind: 'changes', path: 'src/next.ts' },
    })
    const otherConversation = createWorkspaceEditorInput({
      authorityKey: workspaceAuthorityKey({ ...scope, sessionHash: 'session-b' }),
      ...scope,
      sessionHash: 'session-b',
      resource: { kind: 'file', path: 'src/app.ts' },
    })

    assert.notEqual(file.id, changes.id)
    assert.equal(changes.id, nextChangesSelection.id)
    assert.equal(nextChangesSelection.path, 'src/next.ts')
    assert.notEqual(file.id, otherConversation.id)
    assert.match(file.id, /org-a:project-a:session-a:file:src\/app\.ts$/)
    assert.match(changes.id, /org-a:project-a:session-a:changes$/)
  })
})


describe('project workspace single input', () => {
  it('creates the next scoped selection without retaining the previous resource', () => {
    const authorityKey = workspaceAuthorityKey(scope)
    const firstInput = createWorkspaceEditorInput({
      authorityKey,
      ...scope,
      resource: { kind: 'file', path: 'src/app.ts' },
    })
    const nextInput = createWorkspaceEditorInput({
      authorityKey,
      ...scope,
      resource: { kind: 'changes', path: 'src/next.ts' },
    })
    let currentInput = firstInput

    currentInput = nextInput

    assert.equal(currentInput, nextInput)
    assert.equal(currentInput.path, 'src/next.ts')
    assert.equal(currentInput.kind, 'changes')
    assert.notEqual(currentInput.id, firstInput.id)
  })
})
