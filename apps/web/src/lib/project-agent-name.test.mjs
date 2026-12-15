import assert from 'node:assert/strict'
import test from 'node:test'

import { generatedProjectAgentName } from './project-agent-name.ts'

test('generates a stable canonical project-agent key within the manifest limit', () => {
  const key = generatedProjectAgentName(`123 ${'Researcher '.repeat(20)}`)

  assert.match(key, /^[a-z][a-z0-9_-]{0,62}$/)
  assert.ok(key.length <= 63)
  assert.equal(key, generatedProjectAgentName(`123 ${'Researcher '.repeat(20)}`))
})

test('keeps distinct Unicode-only names from collapsing to one hidden key', () => {
  const researcher = generatedProjectAgentName('研究員')
  const analyst = generatedProjectAgentName('分析員')

  assert.match(researcher, /^agent-[a-z0-9]+$/)
  assert.match(analyst, /^agent-[a-z0-9]+$/)
  assert.notEqual(researcher, analyst)
})
