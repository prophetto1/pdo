import assert from 'node:assert/strict'
import test from 'node:test'

import {
  showsThreadHarnessSetup,
  threadAiSettingsHref,
  aiSettingsOrigin,
  readAiSettingsOrigin,
  aiSettingsHref,
  aiSettingsReturn,
} from './harness-setup.ts'

test('Library scope and selected view survive section changes and reload in both directions', () => {
  for (const project of ['alpha', 'beta']) {
    const route = `/o/team/p/${project}/library`
    const origin = aiSettingsOrigin(route, '?category=artifacts&view=table&action=upload')
    assert.equal(origin.projectPublicId, project)
    assert.deepEqual(aiSettingsReturn(origin), { label: 'Back to File Explorer', href: route + '?category=artifacts&view=table' })
    const url = new URL(aiSettingsHref('/o/team/settings/harnesses', origin), 'http://localhost')
    assert.deepEqual(readAiSettingsOrigin(url.search), origin)
    assert.equal(aiSettingsOrigin(route, '?category=all').href, route + '?category=all')
    assert.equal(aiSettingsOrigin(route + '/file-stores').href, route + '/file-stores')
    assert.equal(aiSettingsOrigin(route + '/new').href, route)
  }
})

test('Project Files scope and selected asset view survive section changes and reload', () => {
  const route = '/o/team/p/alpha/project-files'
  const origin = aiSettingsOrigin(route, '?category=artifacts&view=table&action=upload')
  assert.equal(origin?.kind, 'projectFiles')
  assert.ok(origin)
  assert.deepEqual(aiSettingsReturn(origin), { label: 'Back to Project Files', href: route + '?category=artifacts&view=table' })
  assert.equal(readAiSettingsOrigin(new URLSearchParams({ from: origin.href }).toString())?.href, origin.href)
})

test('Back to chat retains main or named room identity and resumes its conversation', () => {
  for (const tail of ['', '/room_42']) {
    const path = '/o/acme/p/beta/session/boot123/chat' + tail
    const origin = aiSettingsOrigin(path, '?setup=harnesses&dock=files')
    assert.deepEqual(aiSettingsReturn(origin), { label: 'Back to chat', href: path })
    assert.equal(readAiSettingsOrigin(new URLSearchParams({ from: path }).toString()).href, path)
  }
})

test('harness setup returns to Projects, Threads, Agents or Skills with only their view state', () => {
  const cases = [
    ['/o/acme/home', '', '/o/acme/projects', 'Back to Projects'],
    ['/o/acme/projects', '?attach=beta', '/o/acme/projects', 'Back to Projects'],
    ['/o/acme/p/beta/recent', '', '/o/acme/p/beta/recent', 'Back to Threads'],
    ['/o/acme/p/beta/agents', '', '/o/acme/p/beta/agents', 'Back to Agents'],
    ['/o/acme/p/beta/agents', '?customizations=skills&action=upload', '/o/acme/p/beta/agents?customizations=skills', 'Back to Skills'],
  ]
  for (const [path, search, href, label] of cases) {
    const origin = aiSettingsOrigin(path, search)
    assert.deepEqual(aiSettingsReturn(origin), { label, href })
    const settings = new URL(aiSettingsHref('/o/acme/settings/harnesses', origin), 'http://localhost')
    assert.deepEqual(readAiSettingsOrigin(settings.search), origin)
  }
})

test('router-matched trailing slashes preserve the canonical project return', async () => {
  const { matchPath } = await import('react-router')
  for (const [pattern, path, kind] of [
    ['/o/:org/p/:project/library', '/o/acme/p/alpha/library', 'library'],
    ['/o/:org/p/:project/project-files', '/o/acme/p/alpha/project-files', 'projectFiles'],
    ['/o/:org/p/:project/library/file-stores', '/o/acme/p/alpha/library/file-stores', 'library'],
    ['/o/:org/p/:project/session/:session/chat', '/o/acme/p/beta/session/main/chat', 'chat'],
    ['/o/:org/p/:project/session/:session/chat/:child', '/o/acme/p/beta/session/main/chat/child', 'chat'],
  ]) {
    for (const suffix of ['/', '//']) {
      const url = path + suffix
      assert.ok(matchPath(pattern, url))
      const origin = aiSettingsOrigin(url)
      assert.equal(origin?.kind, kind)
      assert.equal(origin.href, path)
      assert.deepEqual(readAiSettingsOrigin(new URLSearchParams({ from: url }).toString()), origin)
    }
  }
})

test('only harness setup can open inside a thread and unrelated URL state survives', () => {
  const path = '/o/acme/p/beta/session/main/chat/child'
  const href = threadAiSettingsHref(path, '?dock=files&setup=overview')
  assert.equal(href, path + '?dock=files&setup=harnesses')
  assert.ok(showsThreadHarnessSetup(new URL(href, 'http://localhost').searchParams))
  for (const search of ['', 'setup=overview', 'setup=catalog', 'setup=service-roles', 'setup=voice-library',
    'setup=harnesses&setup=overview', 'setup=overview&setup=harnesses']) {
    assert.equal(showsThreadHarnessSetup(new URLSearchParams(search)), false)
  }
})

test('direct organization entry and malformed origins never become navigation targets', () => {
  assert.equal(aiSettingsHref('/o/acme/settings/harnesses', null), '/o/acme/settings/harnesses')
  assert.deepEqual(aiSettingsReturn(null), { label: 'Back to Projects', href: '/projects' })
  assert.equal(readAiSettingsOrigin('?from=/o/x/p/y/library&from=/o/x/p/z/library'), null)
  for (const target of [
    '//outside.invalid', 'https://outside.invalid', '/home', '/admin/ai/overview',
    '/o/x/p/y/../../library', '/o/x/p/%2f/library', '/o/x/p/y/session/./chat/r',
    '/o/wsp_../p/y/library', '/o/x/p/y/session/sess_../chat/r',
    '/o/x/p/y/session/a//chat/r', '/o/x/p/y/library/../', '/o/x/p/y/session/a/chat/r/s', '/o/x/p/y/agents/new', '/o/x/p/y/library#fragment',
  ]) assert.equal(readAiSettingsOrigin(new URLSearchParams({ from: target }).toString()), null, target)
})
