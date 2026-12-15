import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { fileURLToPath } from 'node:url'

import { createServer, type ViteDevServer } from 'vite'

let vite: ViteDevServer

before(async () => {
  vite = await createServer({
    appType: 'custom',
    logLevel: 'error',
    root: fileURLToPath(new URL('../../..', import.meta.url)),
    server: { middlewareMode: true },
  })
})

after(async () => {
  await vite.close()
})

/**
 * Join menu is definition-navigation only (no CLI multi-instance base matching).
 * Keep a minimal module smoke so the workbench import path stays covered.
 */
test('AgentJoinMenu module exports the menu and mention formatter', async () => {
  const mod = await vite.ssrLoadModule('/src/components/workbench/AgentJoinMenu.tsx')
  assert.equal(typeof mod.AgentJoinMenu, 'function')
  assert.equal(mod.formatMentionAll([]), '')
  assert.equal(
    mod.formatMentionAll([
      {
        name: 'grok',
        kind: 'cli',
        available: true,
        busy: false,
        label: 'Grok',
        color: '#111',
        role: '',
      },
      {
        name: 'claude',
        kind: 'cli',
        available: true,
        busy: false,
        label: 'Claude',
        color: '#da7',
        role: '',
      },
    ]),
    '@grok @claude ',
  )
})

test('Members permits commands only in the resolved main chat on the current route', async () => {
  const { canManageAgentsInChat } = await vite.ssrLoadModule('/src/components/workbench/AgentJoinMenu.tsx')
  const main = { chatHash: 'main', isMain: true }
  const child = { chatHash: 'child', isMain: false }
  assert.equal(canManageAgentsInChat(main, 'main', false), true)
  assert.equal(canManageAgentsInChat(child, 'child', false), false)
  assert.equal(canManageAgentsInChat(main, 'child', false), false)
  assert.equal(canManageAgentsInChat(main, 'main', true), false)
  assert.equal(canManageAgentsInChat(undefined, 'main', false), false)
  assert.equal(canManageAgentsInChat(main, null, false), false)
})
