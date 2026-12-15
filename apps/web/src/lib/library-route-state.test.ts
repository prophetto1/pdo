import assert from 'node:assert/strict'
import test from 'node:test'
import { readLibraryRouteState, writeLibraryRouteState } from './library-route-state.ts'

test('filters round-trip without discarding unrelated query parameters', () => {
  const query = new URLSearchParams('category=artifacts&view=table&keep=1&keep=2')
  const state = readLibraryRouteState('/o/o/p/p/library', query)
  assert.deepEqual(state, { category: 'artifacts', surface: 'project-files', view: 'table', uploadRequested: false })
  assert.equal(writeLibraryRouteState(query, state).toString(), 'category=artifacts&view=table&keep=1&keep=2&surface=project-files')
  assert.deepEqual(writeLibraryRouteState(query, { ...state, category: 'files', view: 'cards' }).getAll('keep'), ['1', '2'])
})

test('file surfaces round-trip and default to File Explorer', () => {
  const query = new URLSearchParams('surface=changes&keep=1')
  const state = readLibraryRouteState('/o/o/p/p/library', query)
  assert.equal(state.surface, 'changes')
  assert.equal(writeLibraryRouteState(query, state).toString(), query.toString())
  const projectFiles = writeLibraryRouteState(query, { ...state, surface: 'project-files' })
  assert.equal(projectFiles.get('surface'), 'project-files')
  assert.equal(readLibraryRouteState('/o/o/p/p/library', projectFiles).surface, 'project-files')
})

test('upload action consumes only its own trigger and defaults invalid filters', () => {
  const query = new URLSearchParams('category=bad&view=bad&action=upload&keep=1')
  const state = readLibraryRouteState('/o/o/p/p/library', query)
  assert.deepEqual(state, { category: 'files', surface: 'project-files', view: 'cards', uploadRequested: true })
  const consumed = writeLibraryRouteState(query, { ...state, uploadRequested: false })
  assert.equal(consumed.get('keep'), '1')
  assert.equal(consumed.get('surface'), 'project-files')
  assert.equal(query.get('action'), 'upload')
  assert.equal(writeLibraryRouteState(new URLSearchParams('action=inspect'), { ...state, uploadRequested: false }).get('action'), 'inspect')
})

test('new pathname remains a trigger until the route wrapper canonically replaces it', () => {
  const query = new URLSearchParams('keep=1&category=all')
  const state = readLibraryRouteState('/o/o/p/p/library/new', query)
  assert.equal(state.uploadRequested, true)
  const consumedQuery = writeLibraryRouteState(query, { ...state, uploadRequested: false })
  assert.equal(readLibraryRouteState('/o/o/p/p/library/new', consumedQuery).uploadRequested, true)
  assert.equal(readLibraryRouteState('/o/o/p/p/library', consumedQuery).uploadRequested, false)
  assert.equal(consumedQuery.get('keep'), '1')
})
