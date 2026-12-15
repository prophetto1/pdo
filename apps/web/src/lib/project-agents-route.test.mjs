import assert from 'node:assert/strict'
import test from 'node:test'

import {
  parseProjectAgentsSearch,
  writeProjectAgentsSearch,
} from './project-agents-route.ts'

test('parses only the separate project agents surface', () => {
  assert.deepEqual(parseProjectAgentsSearch(new URLSearchParams()), { open: false })
  assert.deepEqual(parseProjectAgentsSearch(new URLSearchParams('agents=list')), {
    open: true,
    view: 'list',
  })
  assert.deepEqual(parseProjectAgentsSearch(new URLSearchParams('agents=create-agent')), {
    open: true,
    view: 'create-agent',
  })
  assert.deepEqual(parseProjectAgentsSearch(new URLSearchParams('agents=unknown')), {
    open: false,
  })
})

test('writes project agents state without disturbing unrelated parameters', () => {
  assert.equal(
    writeProjectAgentsSearch(new URLSearchParams('keep=1'), {
      open: true,
      view: 'create-agent',
    }).toString(),
    'keep=1&agents=create-agent',
  )
  assert.equal(
    writeProjectAgentsSearch(new URLSearchParams('keep=1&agents=list'), null).toString(),
    'keep=1',
  )
})
