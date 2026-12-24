import { expect, test, type Page } from '@playwright/test'
import { installProjectPagesFixture, libraryRoute, organization, roomRoute } from './support/project-pages-fixture'
import { openOrganizationAI } from './support/project-navigation'

const orgBase = '/o/' + organization
const catalog = orgBase + '/settings/harnesses'
const root = '/api/o/' + organization
const codex = {
  harness_id: 'codex', provider_key: 'openai', provider_label: 'OpenAI', title: 'Codex',
  icon: 'openai', description: 'OpenAI’s coding agent for the terminal',
}

async function install(page: Page, opts: { shared?: boolean; readOnly?: boolean; chat?: boolean; conflict?: boolean } = {}) {
  const fixture = await installProjectPagesFixture(page, { chat: opts.chat, theme: 'night' })
  const writes: string[] = []
  const probes: string[] = []
  const selected = new Set<string>()
  let shared = opts.shared ?? false
  let setup: { id: string; model_id: string | null } | null = null
  let conflict = opts.conflict
  await page.route('**/api/**', async route => {
    const req = route.request()
    const { pathname: path } = new URL(req.url())
    if (path === '/api/user/organizations') {
      return route.fulfill({ json: { organizations: [
        { public_id: organization, name: 'Fixture organization', role: 'owner', tier: 'local' },
      ] } })
    }
    if (path === '/api/organizations/' + organization + '/provider-catalog/llm-models') {
      return route.fulfill({ json: { items: [
        { model_id: 'proof-model', display_name: 'Proof model', status: 'active' },
      ] } })
    }
    if (/local-runtime\/access|platform-operator\/access|agent-definitions\/(capabilities|setup-presets|execution-options)/.test(path)) {
      probes.push(path)
      return route.fulfill({ status: 403, json: { detail: 'No local access' } })
    }
    if (!path.startsWith(root + '/') || !path.includes('/harness-catalog')) return route.fallback()
    const project = path.match(/\/projects\/([^/]+)\//)?.[1]
    const item = () => ({
      ...codex, enabled: project ? selected.has(project) : shared,
      version: Number(project ? selected.has(project) : shared), offer_version: Number(shared),
      setup,
    })
    if (req.method() === 'GET') return route.fulfill({ json: {
      items: project && !shared ? [] : [item()], can_manage: !opts.readOnly, scope: project ? 'project' : 'organization',
    } })
    expect(req.method()).toBe('PUT')
    expect(path).toMatch(/\/harness-catalog\/codex\/openai(?:\/setup)?$/)
    const body = req.postDataJSON()
    expect(body.operation_id).toMatch(/^[0-9a-f-]{36}$/)
    writes.push(path)
    if (conflict) {
      conflict = false
      return route.fulfill({ status: 409, json: { detail: { code: 'harness_catalog.conflict', message: 'Refresh' } } })
    }
    if (path.endsWith('/setup')) {
      expect(project).toBeUndefined()
      expect(body.expected_offer_version).toBe(item().version)
      shared = true
      setup = { id: 'fixture-setup', model_id: body.configuration.model_id }
      return route.fulfill({ json: item() })
    }
    expect(body.expected_version).toBe(item().version)
    if (project) {
      expect(body.offer_version).toBe(1)
      if (body.enabled) selected.add(project)
      else selected.delete(project)
    } else shared = body.enabled
    return route.fulfill({ json: item() })
  })
  return { ...fixture, writes, probes }
}

test('Organization AI shares a setup without a local operator, then one project opts in', async ({ page }) => {
  const f = await install(page)
  await page.goto(catalog)
  await expect(page.getByRole('heading', { name: 'AI', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Agent Marketplace' })).toBeVisible()
  await page.getByRole('button', { name: 'Share OpenAI Codex CLI', exact: true }).click()
  await page.getByRole('combobox', { name: 'Model' }).click()
  await page.getByRole('option', { name: 'Proof model' }).click()
  expect(f.writes).toEqual([])
  if (process.env.PDO_RUNTIME_SETUP_IMAGES) await page.screenshot({
    path: process.env.PDO_RUNTIME_SETUP_IMAGES + '/organization-runtime-before-save.png',
  })
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByRole('button', { name: '1 installed' })).toBeVisible()
  await expect(page.getByText('Shared with projects').first()).toBeVisible()
  await page.reload()
  await expect(page.getByRole('button', { name: 'Configure OpenAI Codex CLI', exact: true })).toBeVisible()
  await page.goto(catalog + '?' + new URLSearchParams({ from: '/o/' + organization + '/p/project_a/agents' }))
  await page.getByRole('button', { name: /^Add to project/ }).click()
  await expect(page.getByText('1 setup in this project')).toBeVisible()
  await page.goto(catalog + '?' + new URLSearchParams({ from: '/o/' + organization + '/p/project_b/agents' }))
  await expect(page.getByText('0 setups in this project')).toBeVisible()
  await page.goto(catalog + '?' + new URLSearchParams({ from: '/o/' + organization + '/p/project_a/agents' }))
  await expect(page.getByRole('button', { name: /^Remove from project/ })).toBeVisible()
  expect(f.writes).toEqual([root + '/harness-catalog/codex/openai/setup', root + '/projects/project_a/harness-catalog/codex/openai'])
  expect(f.probes).toEqual([])
  await expect(page.getByRole('link', { name: 'Service Roles' })).toHaveCount(0)
  await page.getByRole('link', { name: 'Back to Agents' }).click()
  await expect(page).toHaveURL(new RegExp(orgBase + '/p/project_a/agents$'))
})

test('in-chat AI works with AC absent and keeps the unsent draft', async ({ page }) => {
  const f = await install(page, { chat: true, shared: true })
  await page.goto(roomRoute)
  const composer = page.getByTestId('chat-conversation-column').locator('textarea')
  await composer.fill('Keep the draft')
  await openOrganizationAI(page)
  await expect(page.getByRole('heading', { name: 'Providers & harnesses' })).toBeVisible()
  await expect(page.getByRole('group', { name: 'Catalog scope' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Organization', exact: true })).toHaveCount(0)
  await expect(page.getByRole('combobox', { name: 'Choose a project' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /^Add to project/ })).toBeVisible()
  await expect(page.getByTestId('computer-setup')).toHaveAttribute('data-setup-access', 'allowed')
  await page.getByRole('button', { name: 'Back to thread' }).click()
  await expect(composer).toHaveValue('Keep the draft')
  expect(f.probes.filter(p => p.includes('agent-definitions/'))).toEqual([])
  expect(f.writes).toEqual([])
})

test('read-only scope, mobile search and empty results', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const f = await install(page, { readOnly: true })
  await page.goto(catalog)
  await expect(page.getByText('You have read-only access.')).toBeVisible()
  await expect(page.getByRole('button', { name: /^Share with/ })).toHaveCount(0)
  await page.getByLabel('Search agents').fill('unmatched')
  await expect(page.getByText('No agents match these filters.')).toBeVisible()
  await page.getByRole('button', { name: 'Clear filters', exact: true }).click()
  await expect(page.getByTestId('agent-card-codex')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  expect(f.writes).toEqual([])
})

test('conflicting edits do not show false success or retry silently', async ({ page }) => {
  const f = await install(page, { conflict: true })
  await page.goto(catalog)
  await page.getByRole('button', { name: 'Share OpenAI Codex CLI', exact: true }).click()
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByRole('dialog').getByRole('alert')).toHaveText('Refresh')
  await page.getByRole('dialog').getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByRole('button', { name: '0 installed' })).toBeVisible()
  expect(f.writes).toHaveLength(1)
})

for (const kind of ['organization', 'project'] as const) {
  test(kind + ' sidebar keeps its destinations, selection and scope in compact mode', async ({ page }) => {
    await install(page)
    const isOrg = kind === 'organization'
    await page.goto(isOrg ? orgBase + '/projects' : libraryRoute())
    const rail = page.getByTestId(isOrg ? 'organization-sidebar' : 'context-sidebar')
    const links = rail.locator('nav[aria-label$=" navigation"] a[aria-label]')
    const destinations = () => links.evaluateAll(rows => rows.map(row => [
      row.getAttribute('aria-label'), row.getAttribute('href'), row.getAttribute('aria-current'),
    ]))
    const selectedScope = rail.getByRole('tab', { name: isOrg ? 'Organization' : 'Project', exact: true })
    await expect(selectedScope).toHaveAttribute('aria-selected', 'true')
    if (await rail.getByRole('button', { name: 'Expand navigation' }).isVisible()) {
      await rail.getByRole('button', { name: 'Expand navigation' }).click()
    }
    await expect(rail).toHaveAttribute('data-expanded', 'true')
    const full = await destinations()
    const names = full.map(row => row[0])
    expect(names).toEqual(expect.arrayContaining(isOrg ? ['Home', 'Projects', 'AI', 'Settings'] : ['Threads', 'Agents', 'File Explorer']))
    await rail.getByRole('button', { name: 'Collapse navigation' }).click()
    await expect(rail).toHaveAttribute('data-expanded', 'false')
    await expect(selectedScope).toHaveAttribute('aria-selected', 'true')
    expect(await destinations()).toEqual(full)
    for (const link of await links.all()) {
      await expect(link).toBeVisible()
      await expect(link.locator('svg')).toBeVisible()
    }
    await expect(rail.getByRole('button', { name: /Workspace menu/ })).toHaveCount(0)
    const label = isOrg ? 'AI' : 'Agents'
    await rail.getByRole('link', { name: label, exact: true }).hover()
    await expect(page.getByRole('tooltip', { name: label, exact: true })).toBeVisible()
    if (process.env.PDO_RAIL_SCREENSHOTS) await page.screenshot({
      path: process.env.PDO_RAIL_SCREENSHOTS + '/' + kind + '-compact.png', animations: 'disabled',
    })
    const start = page.url()
    const other = rail.getByRole('tab', { name: isOrg ? 'Project' : 'Organization', exact: true })
    await other.click()
    await expect(rail.getByRole('link', { name: isOrg ? 'Agents' : 'AI', exact: true })).toBeVisible()
    await rail.getByRole('button', { name: 'Expand navigation' }).click()
    await expect(other).toHaveAttribute('aria-selected', 'true')
    await rail.getByRole('button', { name: 'Collapse navigation' }).click()
    await expect(other).toHaveAttribute('aria-selected', 'true')
    await selectedScope.click()
    expect(page.url()).toBe(start)
    await rail.getByRole('link', { name: label, exact: true }).click()
    await expect(page).toHaveURL(new RegExp((isOrg ? catalog : orgBase + '/p/project_a/agents') + '(\\?.*)?$'))
    if (isOrg) {
      await expect(page.getByRole('heading', { name: 'AI', exact: true })).toBeVisible()
      await expect(rail.getByRole('link', { name: 'AI', exact: true })).toHaveAttribute('aria-current', 'page')
      await expect(rail.locator('a[aria-current=page]')).toHaveCount(1)
      await expect(page.locator('[data-admin-ai-settings-nav]')).toHaveCount(0)
      if (process.env.PDO_RAIL_SCREENSHOTS) await page.screenshot({
        path: process.env.PDO_RAIL_SCREENSHOTS + '/organization-ai.png', animations: 'disabled',
      })
    }
  })
}

test('retired bookmarks cannot open old settings or initiate operator checks', async ({ page }) => {
  const f = await install(page)
  await page.goto('/admin/ai/harnesses')
  await expect(page).toHaveURL(new RegExp(catalog + '$'))
  await expect(page.getByRole('heading', { name: 'AI', exact: true })).toBeVisible()
  for (const url of [
    '/admin', '/admin/ai', '/admin/ai/overview', '/admin/ai/catalog/', '/admin/ai/service-roles',
    '/local-environment',
    ...['overview', 'models', 'providers', 'ai-catalog', 'service-roles']
      .map(slug => orgBase + '/settings/' + slug),
  ]) {
    await page.evaluate(path => {
      window.history.pushState({}, '', path)
      window.dispatchEvent(new PopStateEvent('popstate'))
    }, url + '?setup=overview#old')
    await expect(page).toHaveURL(new RegExp(orgBase + '/settings$'))
    await expect(page.getByRole('heading', { name: 'Organization settings' })).toBeVisible()
    await expect(page.locator('a[href^="/admin"],a[href="/local-environment"],[data-admin-ai-settings-nav]')).toHaveCount(0)
  }
  expect(f.probes).toEqual([])
  expect(f.writes).toEqual([])
})

test('wrong organization and invalid project origins cannot load setup', async ({ page }) => {
  const f = await install(page)
  await page.goto('/o/wrong/settings/harnesses')
  await expect(page).toHaveURL(/organization-unavailable/)
  await page.goto(catalog + '?from=/o/wrong/p/project_a/agents')
  await expect(page.getByText('Project unavailable', { exact: true })).toBeVisible()
  await expect(page.getByTestId('harness-codex')).toHaveCount(0)
  expect(f.writes).toEqual([])
})
