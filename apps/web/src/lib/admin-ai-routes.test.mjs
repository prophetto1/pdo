import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ADMIN_AI_NAV_SECTIONS,
  ADMIN_AI_ROUTE_SEGMENTS,
  ADMIN_AI_ROUTES,
  currentAdminAiSection,
  isAdminAiIndex,
  aiSettingsOrigin,
  readAiSettingsOrigin,
  aiSettingsHref,
  aiSettingsReturn,
} from './admin-ai-routes.ts'

test('Library scope and selected view survive section changes and reload in both directions', () => {
  for (const project of ['alpha', 'beta']) {
    const route = `/o/team/p/${project}/library`
    const origin = aiSettingsOrigin(route, '?category=artifacts&view=table&action=upload')
    assert.equal(origin.projectPublicId, project)
    assert.deepEqual(aiSettingsReturn(origin), { label: 'Back to File Explorer', href: route + '?category=artifacts&view=table' })
    for (const { href } of ADMIN_AI_NAV_SECTIONS) {
      assert.deepEqual(readAiSettingsOrigin(new URL(aiSettingsHref(href, origin), 'http://localhost').search), origin)
    }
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

test('workspace settings returns to Projects, Threads, Agents or Skills with only their view state', () => {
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
    const settings = new URL(aiSettingsHref(ADMIN_AI_ROUTES.harnesses, origin), 'http://localhost')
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

test('scoped administration index aliases resolve to Overview for the same origin', async () => {
  const { matchPath } = await import('react-router')
  const chat = '/o/acme/p/beta/session/main/chat/child'
  for (const index of [ADMIN_AI_ROUTES.root, ADMIN_AI_ROUTES.aiRoot]) {
    for (const suffix of ['', '/', '//']) {
      assert.ok(matchPath(index, index + suffix))
      assert.ok(isAdminAiIndex(index + suffix))
      const overview = aiSettingsHref(ADMIN_AI_ROUTES.overview, aiSettingsOrigin(chat))
      assert.equal(readAiSettingsOrigin(new URL(overview, 'http://localhost').search)?.href, chat)
    }
  }
  assert.equal(isAdminAiIndex(ADMIN_AI_ROUTES.harnesses), false)
  assert.equal(isAdminAiIndex('/admin/elsewhere'), false)
})

test('direct organization entry and malformed origins never become navigation targets', () => {
  assert.equal(aiSettingsHref(ADMIN_AI_ROUTES.overview, null), '/admin/ai/overview')
  assert.deepEqual(aiSettingsReturn(null), { label: 'Back to Projects', href: '/projects' })
  assert.equal(readAiSettingsOrigin('?from=/o/x/p/y/library&from=/o/x/p/z/library'), null)
  for (const target of [
    '//outside.invalid', 'https://outside.invalid', '/home', '/admin/ai/overview',
    '/o/x/p/y/../../library', '/o/x/p/%2f/library', '/o/x/p/y/session/./chat/r',
    '/o/wsp_../p/y/library', '/o/x/p/y/session/sess_../chat/r',
    '/o/x/p/y/session/a//chat/r', '/o/x/p/y/library/../', '/o/x/p/y/session/a/chat/r/s', '/o/x/p/y/agents/new', '/o/x/p/y/library#fragment',
  ]) assert.equal(readAiSettingsOrigin(new URLSearchParams({ from: target }).toString()), null, target)
})

test('defines the canonical independent-PDO Admin AI route family', () => {
  assert.deepEqual(ADMIN_AI_ROUTES, {
    root: '/admin',
    aiRoot: '/admin/ai',
    overview: '/admin/ai/overview',
    catalog: '/admin/ai/catalog',
    harnesses: '/admin/ai/harnesses',
    serviceRoles: '/admin/ai/service-roles',
    voiceLibrary: '/admin/ai/voice-library',
  })

  for (const route of [
    ADMIN_AI_ROUTES.overview,
    ADMIN_AI_ROUTES.catalog,
    ADMIN_AI_ROUTES.harnesses,
    ADMIN_AI_ROUTES.serviceRoles,
    ADMIN_AI_ROUTES.voiceLibrary,
  ]) {
    assert.ok(route.startsWith(`${ADMIN_AI_ROUTES.aiRoot}/`))
  }
})

test('builds canonical routes from the relative segments consumed by React Router', () => {
  assert.deepEqual(ADMIN_AI_ROUTE_SEGMENTS, {
    ai: 'ai',
    catalog: 'catalog',
    harnesses: 'harnesses',
    overview: 'overview',
    serviceRoles: 'service-roles',
    voiceLibrary: 'voice-library',
  })
  assert.equal(
    ADMIN_AI_ROUTES.catalog,
    `${ADMIN_AI_ROUTES.aiRoot}/${ADMIN_AI_ROUTE_SEGMENTS.catalog}`,
  )
})

test('keeps one exact five-item AI configuration navigation order', () => {
  assert.deepEqual(ADMIN_AI_NAV_SECTIONS, [
    { href: ADMIN_AI_ROUTES.overview, id: 'overview', label: 'Overview' },
    { href: ADMIN_AI_ROUTES.catalog, id: 'ai-catalog', label: 'Models & connections' },
    { href: ADMIN_AI_ROUTES.harnesses, id: 'harnesses', label: 'Runtimes' },
    { href: ADMIN_AI_ROUTES.serviceRoles, id: 'service-roles', label: 'Service Roles' },
    { href: ADMIN_AI_ROUTES.voiceLibrary, id: 'voice-library', label: 'Voice Library' },
  ])

  assert.equal(new Set(ADMIN_AI_NAV_SECTIONS.map((section) => section.id)).size, 5)
  assert.equal(new Set(ADMIN_AI_NAV_SECTIONS.map((section) => section.label)).size, 5)
  assert.equal(new Set(ADMIN_AI_NAV_SECTIONS.map((section) => section.href)).size, 5)
})

test('resolves exact, trailing-slash, and descendant Admin AI paths', () => {
  assert.equal(currentAdminAiSection(ADMIN_AI_ROUTES.catalog)?.id, 'ai-catalog')
  assert.equal(currentAdminAiSection(`${ADMIN_AI_ROUTES.catalog}/`)?.id, 'ai-catalog')
  assert.equal(currentAdminAiSection(`${ADMIN_AI_ROUTES.serviceRoles}/greeter`)?.id, 'service-roles')
  assert.equal(currentAdminAiSection(ADMIN_AI_ROUTES.aiRoot), null)
  assert.equal(currentAdminAiSection('/admin/observability'), null)
})
