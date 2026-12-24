import { expect, test, type Page } from '@playwright/test'
import type { AgentBuild, AgentProfileDraft, AgentReceipt } from '../../apps/web/src/lib/agent-builds-api'
import { installProjectPagesFixture, libraryRoute, organization, projectPagesWebOrigin } from './support/project-pages-fixture'
import { fulfillPreviewAsset } from './support/preview-asset'

// Use the actual bundle under a non-loopback origin without contacting a hosted service.
const host = 'https://project.pdo.test'
const roster = host + '/o/' + organization + '/p/project_a/agents'
const project = '/api/o/' + organization + '/projects/project_a/'
const setup = { harness_id: 'codex', provider_key: 'openai', provider_label: 'OpenAI', title: 'Codex',
  icon: 'openai', description: 'OpenAI coding agent', enabled: true, version: 1, offer_version: 2 }
const explicitA = { id: 'ba808dd0-335e-4fe7-adc5-ffc3b50d8e01', model_id: 'proof-model-alpha' }
const explicitB = { id: 'ba808dd0-335e-4fe7-adc5-ffc3b50d8e02', model_id: 'proof-model-beta' }

async function install(page: Page, flags: { empty?: boolean; viewer?: boolean; retry?: boolean;
  organizationOwner?: boolean; retrySetup?: boolean; configured?: 'explicit' | 'default'; paused?: boolean;
  legacyAlternative?: boolean; loopback?: boolean } = {}) {
  const fixture = await installProjectPagesFixture(page, { theme: 'night' })
  const writes: Record<string, unknown>[] = []
  const confirmations: Record<string, unknown>[] = []
  const local: string[] = []
  const receipts = new Map<string, AgentReceipt>()
  const agents = new Map<string, AgentBuild>()
  type Choice = typeof setup & { setup: { id: string; model_id: string | null } | null }
  let offer: Choice = { ...setup, setup: flags.configured === 'default' ? { ...explicitA, model_id: null }
    : flags.configured ? explicitA : null }
  let selection: Choice | undefined = flags.empty ? undefined : offer
  let catalogOutage = false
  let writesPaused = flags.paused
  await page.route(flags.loopback ? '**/api/**' : host + '/**', async route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    if (!path.startsWith('/api/')) {
      const asset = new URL(url.pathname + url.search, projectPagesWebOrigin)
      return fulfillPreviewAsset(route, asset.href)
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
    if (path === '/api/organizations/' + organization + '/provider-catalog/llm-models') {
      return route.fulfill({ json: { items: [
        { model_id: 'proof-model', display_name: 'Proof model', status: 'active' },
      ] } })
    }
    if (path === '/api/o/' + organization + '/harness-catalog') {
      if (catalogOutage) return route.fulfill({ status: 503, json: {} })
      const organizationRows = [{ ...offer, enabled: !flags.empty, version: flags.empty ? 0 : offer.offer_version,
        offer_version: flags.empty ? 0 : offer.offer_version },
        ...['claude-code', 'gemini', 'hermes', 'opencode', 'copilot', 'cursor', 'grok-build', 'qwen'].map(id =>
          ({ ...setup, title: id, harness_id: id, enabled: false, version: 0, offer_version: 0 }))]
      return route.fulfill({ json: { scope: 'organization', items: organizationRows, can_manage: Boolean(flags.organizationOwner) } })
    }
    if (path === project + 'harness-catalog') {
      if (catalogOutage) return route.fulfill({ status: 503, json: {} })
      const items = !selection || (flags.retry && writes.length === 1) ? [] : [selection]
      if (flags.legacyAlternative) items.push({ ...setup, harness_id: 'claude-code', title: 'Claude Code',
        provider_key: 'anthropic', provider_label: 'Anthropic', setup: null })
      return route.fulfill({ json: {
        scope: 'project', items, can_manage: !flags.viewer,
      } })
    }
    if (path === project + 'harness-catalog/codex/openai/setup') {
      expect(request.method()).toBe('PUT')
      const body = request.postDataJSON()
      confirmations.push(body)
      if (flags.retrySetup && confirmations.length === 1) return route.fulfill({
        status: 503, json: { detail: { code: 'harness_catalog.unavailable', message: 'Could not confirm this setup. Please retry.' } },
      })
      selection = { ...offer, version: (selection?.version ?? 0) + 1, offer_version: flags.empty ? 1 : offer.offer_version,
        setup: flags.empty ? { id: explicitA.id, model_id: body.configuration?.model_id ?? null } : offer.setup }
      return route.fulfill({ json: selection })
    }
    if (!path.startsWith(project + 'agent-definitions')) return route.fallback()
    const collection = path === project + 'agent-definitions/builds'
    const detail = path.slice((project + 'agent-definitions/').length).match(/^(agent-test(?:-[0-9]+)?)\/build$/)
    if (!collection && !detail) {
      local.push(path)
      return route.fulfill({ status: 404, json: {} })
    }
    const agentId = detail?.[1] ?? (agents.size === 0 ? 'agent-test' : 'agent-test-' + (agents.size + 1))
    let agent = agents.get(agentId)
    if (request.method() === 'GET') return route.fulfill({
      json: collection ? { can_manage: !flags.viewer, items: Array.from(agents.values()) } : agent,
    })
    const body = request.postDataJSON()
    writes.push(body)
    const status = collection ? 201 : 200
    const accepted = receipts.get(body.operation_id)
    if (accepted) return route.fulfill({ status, json: accepted })
    if (writesPaused) return route.fulfill({ status: 503,
      json: { detail: { code: 'agent_build.setup_writes_paused', message: 'New setup writes are paused. Please retry.' } } })
    const receipt = { agent_id: agentId, revision_id: 'revision-' + (receipts.size + 1) }
    const profile: AgentProfileDraft = {
      name: body.name, label: body.label, description: body.description, role: body.role, instructions: body.instructions,
    }
    if (body.setup_action === 'preserve') {
      expect(agent).toBeDefined()
      expect(body.expected_revision).toBe(agent?.revision_id)
      agent = { ...agent!, ...profile, ...receipt }
    } else {
      expect(selection).toBeDefined()
      expect(body).toMatchObject({ selection_version: selection?.version, offer_version: selection?.offer_version })
      const saved = selection!
      const definition = { ...receipt, ...profile, harness_id: saved.harness_id, provider: saved.provider_key,
        organization_public_id: organization, project_public_id: 'project_a', connection_id: null,
        memory: { scope: 'private' as const }, resources: { skills: [], hooks: [], knowledge: [], plugins: [], connectors: [] } }
      if (saved.setup) expect(body.expected_setup_id).toBe(saved.setup.id)
      agent = saved.setup ? { ...definition, schema_version: 2,
        runtime_setup: { setup_id: saved.setup.id, offer_version: saved.offer_version,
          selection_version: saved.version, update_policy: 'pinned' },
        model_preference: saved.setup.model_id ? { mode: 'explicit', model_id: saved.setup.model_id } : { mode: 'harness_default' },
      } : { ...definition, schema_version: 1, model_preference: { mode: 'harness_default' } }
    }
    agents.set(agentId, agent)
    receipts.set(body.operation_id, receipt)
    if (flags.retry && writes.length === 1) return route.fulfill({ status: 503,
      json: { detail: { code: 'agent_build.unavailable', message: 'Please retry.' } } })
    return route.fulfill({ status, json: receipt })
  })
  return { local, writes, fixture, confirmations,
    offerB() {
      offer = { ...offer, setup: explicitB, offer_version: offer.offer_version + 1 }
      if (selection) selection = { ...selection, enabled: false, setup: explicitB, offer_version: offer.offer_version }
    },
    setCatalogOutage(value: boolean) { catalogOutage = value },
    resumeWrites() { writesPaused = false },
  }
}

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'wait' })
})

for (const width of [1440, 390]) {
  test(`hosted roster keeps its layout while loading, failing and confirming empty at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 })
    await install(page)
    let release!: () => void
    const held = new Promise<void>(resolve => { release = resolve })
    await page.route(host + project + 'agent-definitions/builds', async route => {
      await held
      await route.fulfill({ status: 503, json: { detail: { code: 'agent_build.unavailable', message: 'Fixture unavailable' } } })
    }, { times: 1 })

    const main = page.getByRole('main')
    const create = main.getByRole('link', { name: 'New agent', exact: true })
    const empty = main.getByRole('heading', { name: 'No agents yet' })
    const bounds = async () => ({
      header: await main.locator('[data-page-header]').boundingBox(),
      panel: await main.locator('[data-page-section]').boundingBox(),
    })
    try {
      if (width === 1440) {
        await page.goto(host + libraryRoute())
        await page.getByRole('navigation', { name: 'Project navigation' }).getByRole('link', { name: 'Agents', exact: true }).click()
      } else {
        await page.goto(roster)
      }
      await expect(main.getByRole('status').filter({ hasText: /loading agents|checking.*roster/i })).toBeVisible()
      await expect(empty).toHaveCount(0)
      await expect(create).toHaveCount(0)
      await page.evaluate(() => document.fonts.ready.then(() => {}))
      const pending = await bounds()
      release()
      await expect(main.getByRole('alert')).toBeVisible()
      await expect(empty).toHaveCount(0)
      const failed = await bounds()
      await main.getByRole('button', { name: 'Try again' }).click()
      await expect(empty).toBeVisible()
      await expect(create).toBeVisible()
      expect({ failed, empty: await bounds() }).toEqual({ failed: pending, empty: pending })
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    } finally {
      release()
    }
  })
}

test('hosted roster reuses fresh results and refreshes stale results on return to Agents', async ({ page }) => {
  await install(page)
  const endpoint = host + project + 'agent-definitions/builds'
  let reads = 0
  await page.route(endpoint, route => { reads += 1; return route.fallback() })
  const nav = page.getByRole('navigation', { name: 'Project navigation' })
  const agents = nav.getByRole('link', { name: 'Agents', exact: true })
  const library = nav.getByRole('link', { name: 'File Explorer', exact: true })
  const empty = page.getByRole('heading', { name: 'No agents yet' })
  await page.goto(roster)
  await expect(empty).toBeVisible()
  await library.click()
  await agents.click()
  await expect(empty).toBeVisible()
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
  expect(reads).toBe(1)

  await library.click()
  await page.clock.setFixedTime(new Date(Date.now() + 6 * 60 * 1000))
  const refresh = page.waitForResponse(response => response.url() === endpoint && response.ok())
  await agents.click()
  await expect(empty).toBeVisible()
  await refresh
  expect(reads).toBe(2)
})

test('switching projects reads the new project’s roster and permissions', async ({ page }) => {
  await install(page)
  await page.route(host + project.replace('/project_a/', '/project_b/') + 'agent-definitions/builds', route => route.fulfill({
    json: { can_manage: false, items: [{ agent_id: 'beta-agent', revision_id: 'beta-revision', name: 'reviewer',
      label: 'Beta reviewer', harness_id: 'codex', provider: 'openai', description: '' }] },
  }))
  const main = page.getByRole('main')
  await page.goto(roster)
  await expect(main.getByRole('heading', { name: 'No agents yet' })).toBeVisible()
  await expect(main.getByRole('link', { name: 'New agent' })).toBeVisible()
  await page.getByRole('button', { name: 'Project menu, Alpha project' }).click()
  await page.getByRole('menuitem', { name: 'Beta project' }).click()
  await page.getByRole('navigation', { name: 'Project navigation' }).getByRole('link', { name: 'Agents', exact: true }).click()
  await expect(page).toHaveURL(roster.replace('/project_a/', '/project_b/'))
  await expect(main.getByRole('link', { name: /Beta reviewer/ })).toBeVisible()
  await expect(main.getByRole('link', { name: 'New agent' })).toHaveCount(0)
})

test('hosted agent defers connection, retries the same save and edits in place', async ({ page }) => {
  const { writes, local, confirmations } = await install(page, { retry: true })
  await page.goto(roster)
  await page.getByRole('link', { name: 'New agent' }).click()
  await page.getByRole('button', { name: /Choose · Codex/ }).click()
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  expect(confirmations[0]).toMatchObject({ configuration: null })
  await page.getByTestId('agent-setup-name').fill('Research lead')
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await page.getByLabel('Instructions', { exact: true }).fill('Verify citations.')
  await advanceToReview(page)
  await expect(page.getByText('Account deferred · Model not recorded', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Create agent' }).click()
  await expect(page.getByText(/We couldn’t confirm/)).toBeVisible()
  await page.getByRole('button', { name: 'Retry save' }).click()
  await expect(page.getByTestId('saved-instructions')).toHaveText('Verify citations.')
  await expect(page.getByTestId('saved-agent-model')).toHaveText('Model not recorded')
  expect(writes[1]).toEqual(writes[0])
  expect(writes[0]).toMatchObject({ selection_version: 2, offer_version: 2, provider: 'openai', harness_id: 'codex' })
  expect(writes[0]).not.toHaveProperty('connection_id')
  await page.getByRole('main').getByRole('link', { name: 'Agents', exact: true }).click()
  const savedAgent = page.getByRole('main').getByRole('link', { name: /Research lead/ })
  await expect(savedAgent).toBeVisible()
  await savedAgent.click()
  await page.reload()
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: 'Edit agent' }).click()
  await expect(page.getByText('Edit agent', { exact: true })).toBeVisible()
  await expect(page.getByText('Step 4 of 7', { exact: true })).toHaveCount(0)
  await page.getByLabel('Instructions', { exact: true }).fill('Cite primary documents.')
  expect(await page.getByTestId('agent-builder').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await advanceToReview(page)
  expect(await page.getByTestId('agent-builder').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByTestId('saved-instructions')).toHaveText('Cite primary documents.')
  expect(writes[2]).toMatchObject({ setup_action: 'preserve', expected_revision: 'revision-1' })
  expect(writes[2].operation_id).not.toBe(writes[1].operation_id)
  expect(local).toEqual([])
})

async function advanceToReview(page: Page) {
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Capabilities and resources' })).toBeVisible()
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Memory and continuity' })).toBeVisible()
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Review and create' })).toBeVisible()
}

async function confirmCodex(page: Page) {
  await page.getByRole('button', { name: /Choose · Codex/ }).click()
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Name your agent' })).toBeVisible()
}

async function reviewNewAgent(page: Page, model: string) {
  await page.goto(roster + '/new')
  await confirmCodex(page)
  await page.getByTestId('agent-setup-name').fill('Research lead')
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await page.getByLabel('Instructions', { exact: true }).fill('Verify citations.')
  await advanceToReview(page)
  await expect(page.getByText('Step 7 of 7', { exact: true })).toBeVisible()
  await expect(page.getByText('Account deferred · ' + model, { exact: true })).toBeVisible()
}

test('saved model survives a new offer and a catalog outage until explicitly changed', async ({ page }) => {
  test.setTimeout(90000)
  const fixture = await install(page, { configured: 'explicit', organizationOwner: true })
  await reviewNewAgent(page, explicitA.model_id)
  await page.getByRole('button', { name: 'Create agent' }).click()
  await expect(page.getByTestId('saved-agent-model')).toHaveText(explicitA.model_id)
  expect(fixture.writes[0]).toMatchObject({ expected_setup_id: explicitA.id, offer_version: 2, selection_version: 2 })
  const profile = page.url()
  fixture.offerB()
  await page.reload()
  await expect(page.getByText('This saved choice is unavailable for new agent setup changes.')).toBeVisible()
  await expect(page.getByTestId('saved-agent-model')).toHaveText(explicitA.model_id)
  fixture.setCatalogOutage(true)
  await page.reload()
  await expect(page.getByText('Couldn’t load available setups.')).toBeVisible()
  await page.getByRole('button', { name: 'Edit agent' }).click()
  await page.getByLabel('Instructions', { exact: true }).fill('Cite the evidence and note the filing date.')
  await advanceToReview(page)
  await expect(page.getByText('Account deferred · ' + explicitA.model_id, { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByTestId('saved-agent-model')).toHaveText(explicitA.model_id)
  expect(fixture.writes[1]).toEqual({ operation_id: expect.any(String), expected_revision: 'revision-1',
    setup_action: 'preserve', label: 'Research lead', name: expect.stringMatching(/^research-lead-/), description: '', role: 'worker',
    instructions: 'Cite the evidence and note the filing date.' })
  fixture.setCatalogOutage(false)
  await page.reload()
  await page.getByRole('button', { name: 'Edit agent' }).click()
  await page.getByRole('button', { name: 'Change setup' }).click()
  await confirmCodex(page)
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await advanceToReview(page)
  await expect(page.getByText('Account deferred · ' + explicitB.model_id, { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByTestId('saved-agent-model')).toHaveText(explicitB.model_id)
  await expect(page.getByTestId('saved-instructions')).toHaveText('Cite the evidence and note the filing date.')
  await expect(page).toHaveURL(profile)
  expect(fixture.writes[2]).toMatchObject({ setup_action: 'change', expected_revision: 'revision-2',
    expected_setup_id: explicitB.id, offer_version: 3, selection_version: 3 })
  expect(fixture.local).toEqual([])
})

test('configured default and rollout pause retain the exact save request', async ({ page }) => {
  const fixture = await install(page, { configured: 'default', paused: true, legacyAlternative: true })
  await reviewNewAgent(page, 'Harness default')
  await page.getByRole('button', { name: 'Create agent' }).click()
  await expect(page.getByRole('alert')).toContainText(/paused/i)
  expect(fixture.writes[0]).toMatchObject({ expected_setup_id: explicitA.id })
  fixture.resumeWrites()
  await page.getByRole('button', { name: 'Retry save' }).click()
  await expect(page.getByTestId('saved-agent-model')).toHaveText('Harness default')
  expect(fixture.writes[1]).toEqual(fixture.writes[0])
  await page.getByRole('button', { name: 'Edit agent' }).click()
  await page.getByRole('button', { name: 'Change setup' }).click()
  await expect(page.getByRole('button', { name: /Choose · Codex/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /Choose · Claude Code/ })).toHaveCount(0)
  await page.getByRole('button', { name: 'Keep saved setup' }).click()
  await expect(page.getByLabel('Instructions', { exact: true })).toHaveValue('Verify citations.')
})

test('a lost create response can be recovered by reopening the agent from the roster', async ({ page }) => {
  const fixture = await install(page, { configured: 'explicit', retry: true })
  await reviewNewAgent(page, explicitA.model_id)
  await page.getByRole('button', { name: 'Create agent' }).click()
  await expect(page.getByRole('button', { name: 'Retry save' })).toBeVisible()
  await page.goto(roster)
  await page.getByRole('link', { name: /Research lead/ }).click()
  await expect(page.getByTestId('saved-agent-model')).toHaveText(explicitA.model_id)
  await expect(page.getByTestId('saved-instructions')).toHaveText('Verify citations.')
  expect(fixture.writes).toHaveLength(1)
})

test('an organization owner can confirm a new setup inside an empty project', async ({ page }) => {
  const { writes, confirmations } = await install(page, { empty: true, organizationOwner: true, retrySetup: true })
  await page.goto(roster + '/new')
  await expect(page.getByTestId(/^harness-/)).toHaveCount(9)
  if (process.env.PDO_RUNTIME_SETUP_IMAGES) await page.screenshot({
    path: process.env.PDO_RUNTIME_SETUP_IMAGES + '/first-agent-marketplace.png',
  })
  await page.getByRole('button', { name: /Choose · Codex/ }).click()
  await page.getByRole('combobox', { name: 'Model' }).click()
  await page.getByRole('option', { name: 'Proof model' }).click()
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Harness and account' })).toBeVisible()
  expect(confirmations).toEqual([])
  if (process.env.PDO_RUNTIME_SETUP_IMAGES) await page.screenshot({
    path: process.env.PDO_RUNTIME_SETUP_IMAGES + '/first-agent-harness-review.png',
  })
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await expect(page.getByRole('alert')).toHaveText('Could not confirm this setup. Please retry.')
  await expect(page.getByText('OpenAI · proof-model')).toBeVisible()
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Name your agent' })).toBeVisible()
  expect(confirmations[0]).toMatchObject({
    expected_offer_version: 0, expected_selection_version: 0, configuration: { model_id: 'proof-model' },
  })
  expect(confirmations[1]).toEqual(confirmations[0])
  expect(writes).toEqual([])
  if (process.env.PDO_RUNTIME_SETUP_IMAGES) await page.screenshot({
    path: process.env.PDO_RUNTIME_SETUP_IMAGES + '/first-agent-name-after-confirmation.png',
  })
})

test('empty project links directly to Providers & harnesses on mobile', async ({ page }) => {
  const { writes, local } = await install(page, { empty: true })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(roster + '/new')
  await expect(page.getByRole('link', { name: 'Open Providers & harnesses' })).toHaveAttribute('href', /harnesses.*project_a/)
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

test('loopback with a working folder creates two independent cloud agents and reopens both', async ({ page }) => {
  const f = await install(page, { loopback: true, configured: 'explicit', organizationOwner: true })
  const path = '/o/' + organization + '/p/project_a/agents'
  await page.goto(path)
  const main = page.getByRole('main')
  const names = ['Research lead', 'Quality reviewer']
  for (const name of names) {
    await main.getByRole('link', { name: 'New agent', exact: true }).click()
    await expect(main.getByTestId(/^harness-/)).toHaveCount(9)
    if (process.env.PDO_RAIL_SCREENSHOTS && name === names[0]) await page.screenshot({
      path: process.env.PDO_RAIL_SCREENSHOTS + '/new-agent.png', animations: 'disabled',
    })
    await confirmCodex(page)
    await page.getByTestId('agent-setup-name').fill(name)
    await page.getByRole('button', { name: 'Continue', exact: true }).click()
    await page.getByLabel('Instructions', { exact: true }).fill('Instructions for ' + name)
    await advanceToReview(page)
    await page.getByRole('button', { name: 'Create agent' }).click()
    await expect(page.getByTestId('saved-instructions')).toHaveText('Instructions for ' + name)
    await main.getByRole('link', { name: 'Agents', exact: true }).click()
  }
  await page.reload()
  await expect(main.getByTestId('hosted-agent')).toHaveCount(2)
  if (process.env.PDO_RAIL_SCREENSHOTS) await page.screenshot({
    path: process.env.PDO_RAIL_SCREENSHOTS + '/two-agents.png', animations: 'disabled',
  })
  for (const name of names) {
    await main.getByRole('link', { name: new RegExp(name) }).click()
    await expect(page.getByTestId('saved-instructions')).toHaveText('Instructions for ' + name)
    await expect(page.getByTestId('saved-agent-model')).toHaveText(explicitA.model_id)
    await main.getByRole('link', { name: 'Agents', exact: true }).click()
  }
  expect(f.writes).toHaveLength(2)
  expect(f.writes.map(write => write.expected_setup_id)).toEqual([explicitA.id, explicitA.id])
  expect(f.writes[0].operation_id).not.toBe(f.writes[1].operation_id)
  expect(f.local).toEqual([])
})
