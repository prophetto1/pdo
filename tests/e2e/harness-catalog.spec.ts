import { expect, test, type Page } from '@playwright/test'
import { installProjectPagesFixture, organization, roomRoute } from './support/project-pages-fixture'
import { chooseWorkspaceItem } from './support/project-navigation'

const catalog = '/admin/ai/harnesses'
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

test('Runtimes shares a setup without a local operator, then one project opts in', async ({ page }) => {
  const f = await install(page)
  await page.goto(catalog)
  await expect(page.getByRole('heading', { name: 'Providers & harnesses' })).toBeVisible()
  await page.getByRole('button', { name: /^Share with projects/ }).click()
  await page.getByRole('combobox', { name: 'Model' }).click()
  await page.getByRole('option', { name: 'Proof model' }).click()
  expect(f.writes).toEqual([])
  if (process.env.PDO_RUNTIME_SETUP_IMAGES) await page.screenshot({
    path: process.env.PDO_RUNTIME_SETUP_IMAGES + '/organization-runtime-before-save.png',
  })
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('1 setup shared with projects')).toBeVisible()
  await page.reload()
  await expect(page.getByRole('button', { name: /^Stop sharing/ })).toBeVisible()
  await page.getByRole('combobox', { name: 'Choose a project' }).click()
  await page.getByRole('option', { name: 'Alpha project' }).click()
  await page.getByRole('button', { name: /^Add to project/ }).click()
  await expect(page.getByText('1 setup in this project')).toBeVisible()
  await page.getByRole('combobox', { name: 'Choose a project' }).click()
  await page.getByRole('option', { name: 'Beta project' }).click()
  await expect(page.getByText('0 setups in this project')).toBeVisible()
  await page.goto(catalog + '?' + new URLSearchParams({ from: '/o/' + organization + '/p/project_a/agents' }))
  await expect(page.getByRole('button', { name: /^Remove from project/ })).toBeVisible()
  expect(f.writes).toEqual([root + '/harness-catalog/codex/openai/setup', root + '/projects/project_a/harness-catalog/codex/openai'])
  expect(f.probes).toEqual([])
  await page.getByRole('link', { name: 'Service Roles' }).click()
  await expect(page.getByRole('heading', { name: 'Admin access required' })).toBeVisible()
})

test('in-chat Runtimes works with AC absent and keeps the unsent draft', async ({ page }) => {
  const f = await install(page, { chat: true, shared: true })
  await page.goto(roomRoute)
  const composer = page.getByTestId('chat-conversation-column').locator('textarea')
  await composer.fill('Keep the draft')
  await chooseWorkspaceItem(page, 'Runtimes')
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
  await page.getByRole('searchbox').fill('unmatched')
  await page.getByRole('button', { name: 'Clear search' }).click()
  await expect(page.getByTestId('harness-codex')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  expect(f.writes).toEqual([])
})

test('conflicting edits do not show false success or retry silently', async ({ page }) => {
  const f = await install(page, { conflict: true })
  await page.goto(catalog)
  await page.getByRole('button', { name: /^Share with projects/ }).click()
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByRole('dialog').getByRole('alert')).toHaveText('Refresh')
  await page.getByRole('dialog').getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByText('0 setups shared with projects')).toBeVisible()
  expect(f.writes).toHaveLength(1)
})
