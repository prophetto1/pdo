import { expect, test, type Page } from '@playwright/test'
import { installProjectPagesFixture, organization } from './support/project-pages-fixture'

// Use the actual bundle under a non-loopback origin without contacting a hosted service.
const host = 'https://project.pdo.test'
const roster = host + '/o/' + organization + '/p/project_a/agents'
const project = '/api/o/' + organization + '/projects/project_a/'
const setup = { harness_id: 'codex', provider_key: 'openai', provider_label: 'OpenAI', title: 'Codex',
  icon: 'openai', description: 'OpenAI coding agent', enabled: true, version: 1, offer_version: 2 }

async function install(page: Page, flags: { empty?: boolean; viewer?: boolean; retry?: boolean } = {}) {
  const fixture = await installProjectPagesFixture(page, { theme: 'night' })
  const writes: Record<string, unknown>[] = []
  const local: string[] = []
  let agent: Record<string, unknown> | undefined
  await page.route(host + '/**', async route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    if (!path.startsWith('/api/')) {
      const asset = new URL(url.pathname + url.search, 'http://127.0.0.1:8816')
      return route.fulfill({ response: await route.fetch({ url: asset.href }) })
    }
    // The global header reads cloud-side device inventory on every project page.
    // Deny that read to prove it can fail without blocking the builder.
    if (request.method() === 'GET' && path === '/api/organizations/' + organization +
        '/projects/project_a/local-runtime-bindings') {
      return route.fulfill({ status: 403, json: { detail: 'Device inventory unavailable' } })
    }
    if (/local-runtime|platform-operator|execution-options|setup-presets/.test(path)) {
      local.push(path)
      return route.fulfill({ status: 403, json: {} })
    }
    if (path === project + 'harness-catalog') return route.fulfill({ json: {
      scope: 'project', items: flags.empty || (flags.retry && writes.length === 1) ? [] : [setup],
      can_manage: !flags.viewer,
    } })
    if (!path.startsWith(project + 'agent-definitions')) return route.fallback()
    const collection = path === project + 'agent-definitions/builds'
    if (!collection && path !== project + 'agent-definitions/agent-test/build') {
      local.push(path)
      return route.fulfill({ status: 404, json: {} })
    }
    if (request.method() === 'GET') return route.fulfill({
      json: collection ? { can_manage: !flags.viewer, items: agent ? [agent] : [] } : agent,
    })
    writes.push(request.postDataJSON())
    if (flags.retry && writes.length === 2) return route.fulfill({
      status: 201, json: { agent_id: 'agent-test', revision_id: 'revision-1' },
    })
    const receipt = { agent_id: 'agent-test', revision_id: 'revision-' + writes.length }
    agent = { ...request.postDataJSON(), ...receipt }
    if (flags.retry && writes.length === 1) return route.fulfill({ status: 503,
      json: { detail: { code: 'agent_build.unavailable', message: 'Please retry.' } } })
    return route.fulfill({ status: collection ? 201 : 200, json: receipt })
  })
  return { local, writes, fixture }
}

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'wait' })
})

test('hosted agent defers connection, retries the same save and edits in place', async ({ page }) => {
  const { writes, local } = await install(page, { retry: true })
  await page.goto(roster)
  await page.getByRole('link', { name: 'New agent' }).click()
  await page.getByRole('button', { name: /Choose · Codex/ }).click()
  await page.getByTestId('agent-setup-name').fill('Research lead')
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await page.getByRole('button', { name: 'Set up later', exact: true }).click()
  await page.getByLabel('Instructions', { exact: true }).fill('Verify citations.')
  await page.getByRole('button', { name: 'Review', exact: true }).click()
  await page.getByRole('button', { name: 'Save agent' }).click()
  await expect(page.getByText(/We couldn’t confirm/)).toBeVisible()
  await page.getByRole('button', { name: 'Retry save' }).click()
  await expect(page.getByTestId('saved-instructions')).toHaveText('Verify citations.')
  expect(writes[1]).toEqual(writes[0])
  expect(writes[0]).toMatchObject({ selection_version: 1, offer_version: 2, provider: 'openai', harness_id: 'codex' })
  expect(writes[0]).not.toHaveProperty('connection_id')
  await page.reload()
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: 'Edit agent' }).click()
  await page.getByLabel('Instructions', { exact: true }).fill('Cite primary documents.')
  expect(await page.getByTestId('agent-builder').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await page.getByRole('button', { name: 'Review', exact: true }).click()
  expect(await page.getByTestId('agent-builder').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByTestId('saved-instructions')).toHaveText('Cite primary documents.')
  expect(writes[2]).toMatchObject({ expected_revision: 'revision-1' })
  expect(writes[2].operation_id).not.toBe(writes[1].operation_id)
  expect(local).toEqual([])
})

test('empty project offers the project Runtimes path on mobile', async ({ page }) => {
  const { writes, local } = await install(page, { empty: true })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(roster + '/new')
  await expect(page.getByRole('link', { name: 'Open Runtimes' })).toHaveAttribute('href', /harnesses.*project_a/)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect([...writes, ...local]).toEqual([])
})

test('viewer sees a read-only roster', async ({ page }) => {
  const { writes, local } = await install(page, { viewer: true })
  await page.goto(roster)
  await expect(page.getByText('No agents yet')).toBeVisible()
  await expect(page.getByRole('link', { name: 'New agent' })).toHaveCount(0)
  expect([...writes, ...local]).toEqual([])
})

test('viewer cannot create from a fresh direct link', async ({ page }) => {
  const { writes, local } = await install(page, { viewer: true })
  await page.goto(roster + '/new')
  await expect(page.getByText('Only project owners and editors can change agents.')).toBeVisible()
  expect([...writes, ...local]).toEqual([])
})
