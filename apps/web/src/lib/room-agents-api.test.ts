import assert from 'node:assert/strict'
import { after, before, describe, it } from 'node:test'
import { fileURLToPath } from 'node:url'

import { createServer, type ViteDevServer } from 'vite'

const REQUIRED_ROOM_AGENTS_API_EXPORTS = [
  'parseRoomLiveAgents',
  'roomAgentStatusPath',
  'roomAgentStatusQueryKey',
  'roomInvocationOptionsPath',
  'roomInvocationOptionsQueryKey',
  'createRoomInvocation',
  'stopRoomInvocation',
] as const

type RoomAgentsApi = Pick<
  typeof import('./room-agents-api'),
  (typeof REQUIRED_ROOM_AGENTS_API_EXPORTS)[number]
>

function assertRoomAgentsApi(
  value: Record<string, unknown>,
): asserts value is Record<string, unknown> & RoomAgentsApi {
  for (const name of REQUIRED_ROOM_AGENTS_API_EXPORTS) {
    assert.equal(typeof value[name], 'function', `missing room-agents-api export ${name}`)
  }
}

let roomAgentsApi: RoomAgentsApi
let vite: ViteDevServer

before(async () => {
  vite = await createServer({
    appType: 'custom',
    logLevel: 'error',
    root: fileURLToPath(new URL('../..', import.meta.url)),
    server: { middlewareMode: true },
  })
  const loaded = await vite.ssrLoadModule('/src/lib/room-agents-api.ts')
  assertRoomAgentsApi(loaded)
  roomAgentsApi = loaded
})

after(async () => {
  await vite.close()
})

describe('room agent status scope', () => {
  it('puts organization, project, and session scope in both the request path and query key', () => {
    const scope = {
      organizationPublicId: 'workspace alpha',
      projectPublicId: 'project beta',
      sessionHash: 'room/one',
    }

    assert.equal(roomAgentsApi.roomAgentStatusPath(scope),
      '/api/status?organization_public_id=workspace+alpha&project_public_id=project+beta&session_hash=room%2Fone',
    )
    assert.deepEqual(roomAgentsApi.roomAgentStatusQueryKey(scope), [
      'room-agent-status',
      'workspace alpha',
      'project beta',
      'room/one',
    ])
  })
})

describe('repository actor invocation scope', () => {
  it('requires organization, project, and room scope in the invocation options path', () => {
    const scope = {
      organizationPublicId: 'workspace alpha',
      projectPublicId: 'project beta',
      sessionHash: 'room/one',
    }
    assert.equal(roomAgentsApi.roomInvocationOptionsPath(scope),
      '/api/local-runtime/room-invocation-options?organization_public_id=workspace+alpha&project_public_id=project+beta&session_hash=room%2Fone',
    )
    assert.deepEqual(roomAgentsApi.roomInvocationOptionsQueryKey(scope), [
      'room-invocation-options',
      'workspace alpha',
      'project beta',
      'room/one',
    ])
  })

  it('keeps the selected chat in the options request and separately caches each chat', () => {
    const room = { organizationPublicId: 'org', projectPublicId: 'project', sessionHash: 'session' }
    const main = { ...room, chatHash: 'main/one + two' }
    const sibling = { ...room, chatHash: 'another' }
    const url = new URL(roomAgentsApi.roomInvocationOptionsPath(main), 'http://localhost')
    assert.equal(url.searchParams.get('chat_hash'), main.chatHash)
    const roomKey = roomAgentsApi.roomInvocationOptionsQueryKey(room)
    assert.deepEqual(roomAgentsApi.roomInvocationOptionsQueryKey(main), [...roomKey, main.chatHash])
    assert.notDeepEqual(roomAgentsApi.roomInvocationOptionsQueryKey(main), roomAgentsApi.roomInvocationOptionsQueryKey(sibling))
  })

  it('sends the same selected chat on Call and Stop and preserves older room-only callers', async (t) => {
    const room = { organizationPublicId: 'org', projectPublicId: 'project', sessionHash: 'session' }
    const call = { actorId: 'fixture', harnessProfileId: 'codex', modelProfileId: null }
    const stop = { runtimeSessionId: 'rt_fixture' }
    const bodies: Record<string, unknown>[] = []
    t.mock.method(globalThis, 'fetch', async (_url: string, init: RequestInit) => {
      bodies.push(JSON.parse(String(init.body)))
      return Response.json({})
    })
    await roomAgentsApi.createRoomInvocation({ ...room, ...call, chatHash: 'main' })
    await roomAgentsApi.stopRoomInvocation({ ...room, ...stop, chatHash: 'main' })
    await roomAgentsApi.createRoomInvocation({ ...room, ...call })
    await roomAgentsApi.stopRoomInvocation({ ...room, ...stop })
    assert.deepEqual(bodies.map(body => body.chat_hash), ['main', 'main', undefined, undefined])
    assert.ok(bodies.every(body => body.organization_public_id === 'org' && body.project_public_id === 'project' && body.session_hash === 'session'))
    assert.ok(bodies.slice(2).every(body => !Object.hasOwn(body, 'chat_hash')))
  })
})

describe('parseRoomLiveAgents', () => {
  it('skips paused and lists live agents', () => {
    const agents = roomAgentsApi.parseRoomLiveAgents({
      paused: false,
      grok: {
        available: true,
        busy: false,
        label: 'Live-Grok',
        color: '#111',
        kind: 'cli',
        role: '',
        name: 'ignored',
      },
      claude: {
        available: false,
        busy: false,
        label: 'Claude',
        color: '#da7756',
        kind: 'cli',
        role: '',
        name: 'ignored',
      },
    })
    assert.deepEqual(agents.map((a) => a.name), ['claude', 'grok'])
    assert.equal(agents.find((a) => a.name === 'grok')?.available, true)
    assert.equal(agents.find((a) => a.name === 'grok')?.label, 'Live-Grok')
  })
})
