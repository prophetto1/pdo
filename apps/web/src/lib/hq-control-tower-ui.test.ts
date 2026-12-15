import assert from 'node:assert/strict'
import { describe, it } from 'node:test'

import {
  buildControlTowerViewModel,
  composerScopeChips,
  isActorPersonRow,
  parseDemoState,
  preferredRecentRoomId,
  primaryHarness,
  recentRoomsForRepository,
  resolveColdStartMode,
  resolveLastRepository,
  HQ_DEMO_ACTORS,
  HQ_DEMO_LAST_REPOSITORY_ID,
  HQ_DEMO_RECENT_ROOMS,
  HQ_DEMO_REPOSITORIES,
} from './hq-control-tower-ui.ts'

describe('resolveLastRepository', () => {
  it('auto-binds last known theater when still in catalog', () => {
    const repo = resolveLastRepository('jwc', HQ_DEMO_REPOSITORIES)
    assert.equal(repo?.id, 'jwc')
  })

  it('falls back to first catalog entry when last is unknown', () => {
    const repo = resolveLastRepository('missing', HQ_DEMO_REPOSITORIES)
    assert.equal(repo?.id, HQ_DEMO_REPOSITORIES[0]!.id)
  })

  it('returns null only when catalog is empty', () => {
    assert.equal(resolveLastRepository('jwc', []), null)
  })
})

describe('resolveColdStartMode', () => {
  it('chooses theater only when repository is missing', () => {
    assert.equal(resolveColdStartMode(null), 'choose-theater')
    assert.equal(resolveColdStartMode(undefined), 'choose-theater')
    assert.equal(resolveColdStartMode({ id: '', label: 'x', path: '' }), 'choose-theater')
  })

  it('returns to work when a repository is auto-bound', () => {
    assert.equal(resolveColdStartMode(HQ_DEMO_REPOSITORIES[0]!), 'return-to-work')
  })
})

describe('recentRoomsForRepository / preferredRecentRoomId', () => {
  it('filters rooms to the selected repository only', () => {
    const jwc = recentRoomsForRepository(HQ_DEMO_RECENT_ROOMS, 'jwc')
    assert.ok(jwc.length >= 2)
    assert.ok(jwc.every((r) => r.repositoryId === 'jwc'))
    assert.deepEqual(recentRoomsForRepository(HQ_DEMO_RECENT_ROOMS, null), [])
  })

  it('prefers last room id then first recent', () => {
    const rooms = recentRoomsForRepository(HQ_DEMO_RECENT_ROOMS, 'jwc')
    assert.equal(preferredRecentRoomId(rooms, 'room-identity'), 'room-identity')
    assert.equal(preferredRecentRoomId(rooms, null), rooms[0]!.id)
  })
})

describe('isActorPersonRow / harness secondary', () => {
  it('accepts actor rows with harness attachments', () => {
    assert.equal(isActorPersonRow(HQ_DEMO_ACTORS[0]!), true)
  })

  it('rejects peer-only CLI brand person labels', () => {
    assert.equal(isActorPersonRow({ label: 'Grok', harnesses: [] }), false)
    assert.equal(isActorPersonRow({ label: 'Codex', harnesses: [] }), false)
    assert.equal(isActorPersonRow({ label: 'claude' }), false)
  })

  it('exposes primary harness under the actor, not as a person', () => {
    const primary = primaryHarness(HQ_DEMO_ACTORS[0]!)
    assert.ok(primary)
    assert.equal(primary!.profile, 'codex')
    assert.equal(primary!.primary, true)
  })
})

describe('composerScopeChips', () => {
  it('formats Repo · Room · To: cues from shipped helper', () => {
    const chips = composerScopeChips({
      repositoryLabel: 'JWC',
      roomTitle: 'Plan slice',
      stickyTo: ['General'],
    })
    assert.equal(chips.repo, 'JWC')
    assert.equal(chips.room, 'Plan slice')
    assert.equal(chips.to, '@General')
  })
})

describe('buildControlTowerViewModel — low friction', () => {
  it('no-repo is rare recovery, not default product path', () => {
    const vm = buildControlTowerViewModel('no-repo')
    assert.equal(vm.mode, 'choose-theater')
    assert.equal(vm.repository, null)
    assert.equal(vm.repoIsQuietStatus, false)
    assert.ok(vm.emptyTheaterPrompt)
    assert.match(vm.emptyTheaterPrompt!, /only needed once|bound/i)
  })

  it('return auto-binds last theater and resumes preferred room', () => {
    const vm = buildControlTowerViewModel('return')
    assert.equal(vm.mode, 'return-to-work')
    assert.equal(vm.repository?.id, HQ_DEMO_LAST_REPOSITORY_ID)
    assert.equal(vm.repoIsQuietStatus, true)
    assert.equal(vm.showRoomStage, true)
    assert.ok(vm.preferredRoomId)
    assert.ok(vm.roomTitle)
    assert.ok(vm.recentRooms.every((r) => r.repositoryId === 'jwc'))
  })

  it('room is populated with actors (not brand-only people)', () => {
    const vm = buildControlTowerViewModel('room')
    assert.equal(vm.showRoomStage, true)
    assert.equal(vm.repoIsQuietStatus, true)
    for (const actor of vm.actors) {
      assert.equal(isActorPersonRow(actor), true)
      assert.ok(actor.harnesses.length >= 1)
    }
  })
})

describe('parseDemoState', () => {
  it('defaults to resume, not choose-theater ceremony', () => {
    assert.equal(parseDemoState(null), 'return')
    assert.equal(parseDemoState(''), 'return')
    assert.equal(parseDemoState('no-repo'), 'no-repo')
    assert.equal(parseDemoState('room'), 'room')
  })
})
