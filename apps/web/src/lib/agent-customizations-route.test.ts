import assert from 'node:assert/strict'
import test from 'node:test'

import {
  DEFAULT_PROJECT_CUSTOMIZATION_SECTION,
  PROJECT_CUSTOMIZATION_SECTIONS,
  parseAgentCustomizationsSearch,
  writeAgentCustomizationsSearch,
} from './agent-customizations-route.ts'

test('parses closed and supported section states', () => {
  assert.deepEqual(parseAgentCustomizationsSearch(new URLSearchParams()), { open: false })
  assert.deepEqual(
    parseAgentCustomizationsSearch(new URLSearchParams('customizations=skills')),
    { open: true, section: 'skills' },
  )
  assert.deepEqual(
    parseAgentCustomizationsSearch(new URLSearchParams('customizations=agents')),
    { open: true, section: 'agents' },
  )
  assert.deepEqual(
    parseAgentCustomizationsSearch(new URLSearchParams('customizations=overview')),
    { open: true, section: 'overview' },
  )
  assert.equal(DEFAULT_PROJECT_CUSTOMIZATION_SECTION, 'overview')
  assert.deepEqual(PROJECT_CUSTOMIZATION_SECTIONS, [
    'overview',
    'agents',
    'skills',
    'instructions',
    'memory',
    'hooks',
    'mcp',
    'plugins',
    'tools',
    'harness',
  ])
  assert.deepEqual(
    parseAgentCustomizationsSearch(new URLSearchParams('customizations=memory')),
    { open: true, section: 'memory' },
  )
  assert.deepEqual(
    parseAgentCustomizationsSearch(new URLSearchParams('customizations=harness')),
    { open: true, section: 'harness' },
  )
  assert.deepEqual(
    parseAgentCustomizationsSearch(new URLSearchParams('customizations=unknown')),
    { open: false },
  )
})

test('writes canonical modal state and preserves unrelated parameters', () => {
  assert.equal(
    writeAgentCustomizationsSearch(new URLSearchParams('keep=1'), null).toString(),
    'keep=1',
  )
  assert.equal(
    writeAgentCustomizationsSearch(
      new URLSearchParams('keep=1&customizationView=create-agent'),
      { open: true, section: 'memory' },
    ).toString(),
    'keep=1&customizations=memory',
  )
  assert.equal(
    writeAgentCustomizationsSearch(
      new URLSearchParams('keep=1&customizations=agents&customizationView=create-agent'),
      { open: false },
    ).toString(),
    'keep=1',
  )
  assert.equal(
    writeAgentCustomizationsSearch(
      new URLSearchParams('keep=1'),
      { open: true, section: 'agents' },
    ).toString(),
    'keep=1&customizations=agents',
  )
})
