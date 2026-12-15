import assert from 'node:assert/strict'
import test from 'node:test'

import { ProjectWorkspaceDocumentController } from './project-workspace-document-controller.ts'

const authority = 'org:project:session:repository:attachment'

function payload(path: string, content: string, revision: string) {
  return {
    content,
    path,
    repository_attachment_public_id: 'attachment',
    repository_public_id: 'repository',
    revision,
    size: new TextEncoder().encode(content).length,
  }
}

test('seed, edit, hidden draft, discard, and authority isolation', () => {
  const controller = new ProjectWorkspaceDocumentController()
  controller.seed(authority, payload('a.txt', 'base', 'a'.repeat(64)))
  controller.edit(authority, 'a.txt', 'draft')
  controller.seed(authority, payload('b.txt', 'second', 'b'.repeat(64)))

  assert.equal(controller.getBuffer(authority, 'a.txt')?.draft, 'draft')
  assert.equal(controller.getBuffer(authority, 'a.txt')?.dirty, true)
  assert.equal(controller.getBuffer(`${authority}:other`, 'a.txt'), null)
  controller.discard(authority, 'a.txt')
  assert.equal(controller.getBuffer(authority, 'a.txt')?.draft, 'base')
  assert.equal(controller.getBuffer(authority, 'a.txt')?.dirty, false)
})

test('save snapshot is immutable and typing during save remains dirty', () => {
  const controller = new ProjectWorkspaceDocumentController()
  controller.seed(authority, payload('a.txt', 'base', 'a'.repeat(64)))
  controller.edit(authority, 'a.txt', 'sent')
  const request = controller.beginSave(authority, 'a.txt')
  assert.equal(request?.snapshot, 'sent')
  controller.edit(authority, 'a.txt', 'typed later')
  controller.settleSaveSuccess(
    authority,
    'a.txt',
    request!.id,
    payload('a.txt', 'sent', 'b'.repeat(64)),
  )

  const buffer = controller.getBuffer(authority, 'a.txt')
  assert.equal(buffer?.base, 'sent')
  assert.equal(buffer?.draft, 'typed later')
  assert.equal(buffer?.dirty, true)
  assert.equal(buffer?.baseRevision, 'b'.repeat(64))
})

test('an older save response cannot clear a newer disk snapshot', () => {
  const controller = new ProjectWorkspaceDocumentController()
  controller.seed(authority, payload('a.txt', 'base', 'a'.repeat(64)))
  controller.edit(authority, 'a.txt', 'sent')
  const request = controller.beginSave(authority, 'a.txt')!
  controller.seed(authority, payload('a.txt', 'newer disk', 'c'.repeat(64)))

  controller.settleSaveSuccess(
    authority,
    'a.txt',
    request.id,
    payload('a.txt', 'sent', 'b'.repeat(64)),
  )

  const buffer = controller.getBuffer(authority, 'a.txt')
  assert.equal(buffer?.baseRevision, 'b'.repeat(64))
  assert.equal(buffer?.conflictSnapshot?.revision, 'c'.repeat(64))
  assert.equal(buffer?.diskChanged, true)
})

test('late save responses are ignored and conflict snapshot supports revert', () => {
  const controller = new ProjectWorkspaceDocumentController()
  controller.seed(authority, payload('a.txt', 'base', 'a'.repeat(64)))
  controller.edit(authority, 'a.txt', 'draft')
  const request = controller.beginSave(authority, 'a.txt')!
  const disk = payload('a.txt', 'disk', 'c'.repeat(64))
  controller.settleSaveError(
    authority,
    'a.txt',
    request.id,
    { code: 'workspace_revision_conflict', message: 'changed' },
    disk,
  )
  controller.settleSaveSuccess(authority, 'a.txt', request.id, disk)
  assert.equal(controller.getBuffer(authority, 'a.txt')?.draft, 'draft')
  assert.equal(controller.getBuffer(authority, 'a.txt')?.diskChanged, true)

  controller.revertToConflict(authority, 'a.txt')
  assert.equal(controller.getBuffer(authority, 'a.txt')?.draft, 'disk')
  assert.equal(controller.getBuffer(authority, 'a.txt')?.dirty, false)
})

test('disk events refresh clean buffers but retain dirty drafts', () => {
  const controller = new ProjectWorkspaceDocumentController()
  controller.seed(authority, payload('clean.txt', 'one', '1'.repeat(64)))
  controller.seed(authority, payload('clean.txt', 'two', '2'.repeat(64)))
  assert.equal(controller.getBuffer(authority, 'clean.txt')?.draft, 'two')

  controller.seed(authority, payload('dirty.txt', 'one', '1'.repeat(64)))
  controller.edit(authority, 'dirty.txt', 'draft')
  controller.seed(authority, payload('dirty.txt', 'disk', '2'.repeat(64)))
  assert.equal(controller.getBuffer(authority, 'dirty.txt')?.draft, 'draft')
  assert.equal(controller.getBuffer(authority, 'dirty.txt')?.diskChanged, true)
})

test('dirty buffers list in deterministic path order and dispose exactly', () => {
  const controller = new ProjectWorkspaceDocumentController()
  controller.seed(authority, payload('z.txt', 'z', '1'.repeat(64)))
  controller.seed(authority, payload('a.txt', 'a', '2'.repeat(64)))
  controller.edit(authority, 'z.txt', 'Z')
  controller.edit(authority, 'a.txt', 'A')
  assert.deepEqual(controller.dirtyBuffers(authority).map((item) => item.path), [
    'a.txt',
    'z.txt',
  ])
  controller.dispose(authority)
  assert.equal(controller.listBuffers().length, 0)
})

test('save all is ordered and stops on a dirty or failed settlement', async () => {
  const controller = new ProjectWorkspaceDocumentController()
  controller.seed(authority, payload('z.txt', 'z', '1'.repeat(64)))
  controller.seed(authority, payload('a.txt', 'a', '2'.repeat(64)))
  controller.edit(authority, 'z.txt', 'Z')
  controller.edit(authority, 'a.txt', 'A')
  const order: string[] = []

  const result = await controller.saveAll(authority, async (buffer) => {
    order.push(buffer.path)
    if (buffer.path === 'a.txt') {
      const request = controller.beginSave(authority, buffer.path)!
      controller.settleSaveSuccess(
        authority,
        buffer.path,
        request.id,
        payload(buffer.path, request.snapshot, '3'.repeat(64)),
      )
      return true
    }
    return false
  })

  assert.deepEqual(order, ['a.txt', 'z.txt'])
  assert.deepEqual(result, { failingPath: 'z.txt', ok: false })
  assert.equal(controller.getBuffer(authority, 'a.txt')?.dirty, false)
  assert.equal(controller.getBuffer(authority, 'z.txt')?.dirty, true)
})

test('disposeDocument preserves dirty buffers unless discard was confirmed', () => {
  const controller = new ProjectWorkspaceDocumentController()
  controller.seed(authority, payload('a.txt', 'a', '1'.repeat(64)))
  controller.edit(authority, 'a.txt', 'A')
  assert.equal(controller.disposeDocument(authority, 'a.txt'), false)
  controller.discard(authority, 'a.txt')
  assert.equal(controller.disposeDocument(authority, 'a.txt'), true)
  assert.equal(controller.getBuffer(authority, 'a.txt'), null)
})

test('registered Monaco models are disposed exactly with their document authority', () => {
  const controller = new ProjectWorkspaceDocumentController()
  const disposed: string[] = []
  const model = (name: string) => {
    let isDisposed = false
    return {
      dispose: () => {
        assert.equal(isDisposed, false)
        isDisposed = true
        disposed.push(name)
      },
      isDisposed: () => isDisposed,
    }
  }
  const first = model('first')
  const second = model('second')
  const otherAuthority = `${authority}:other`
  controller.seed(authority, payload('a.txt', 'a', '1'.repeat(64)))
  controller.seed(authority, payload('b.txt', 'b', '2'.repeat(64)))
  controller.seed(otherAuthority, payload('a.txt', 'other', '3'.repeat(64)))
  controller.registerModel(authority, 'a.txt', first)
  controller.registerModel(authority, 'b.txt', second)
  controller.registerModel(otherAuthority, 'a.txt', model('other'))

  assert.equal(controller.disposeDocument(authority, 'a.txt'), true)
  assert.deepEqual(disposed, ['first'])
  controller.dispose(authority)
  assert.deepEqual(disposed, ['first', 'second'])
  controller.dispose()
  assert.deepEqual(disposed, ['first', 'second', 'other'])
})
