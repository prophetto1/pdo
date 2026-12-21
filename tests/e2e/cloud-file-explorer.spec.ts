import { test, expect, type Page } from '@playwright/test'
import { installProjectPagesFixture, libraryRoute, organization, projectPagesWebOrigin } from './support/project-pages-fixture'
import { fulfillPreviewAsset } from './support/preview-asset'

const base = '/api/o/' + organization + '/projects'
const hosted = 'https://project.pdo.test'
const setupId = 'e8b5d354-1f3e-5393-9f02-a73215c52f2f'
const revision = 'bd911475-f189-4422-a42a-84218269c532'
const file = 'Read the project brief.\n'
const agent = {
  schema_version: 2, agent_id: 'agent_a', revision_id: revision, organization_public_id: organization,
  project_public_id: 'project_a', name: 'astra', label: 'Astra', role: 'worker', description: 'Writer',
  harness_id: 'codex', provider: 'openai', instructions: 'Draft release notes.', connection_id: null,
  model_preference: { mode: 'explicit', model_id: 'original-model' },
  runtime_setup: { setup_id: setupId, offer_version: 2, selection_version: 1, update_policy: 'pinned' },
  memory: { scope: 'private' }, resources: { skills: [], hooks: [], knowledge: [], plugins: [], connectors: [] },
}

async function install(page: Page, role = 'owner', attached = false) {
  const fixture = await installProjectPagesFixture(page, { theme: attached ? 'night' : 'day' })
  const reads: string[] = []
  const unexpected: string[] = []
  const state = { revision, project: 'project_a', error: false, legacy: false, role }
  await page.route('**/*', async route => {
    const req = route.request()
    const url = new URL(req.url())
    const path = url.pathname
    if (!path.startsWith('/api/')) {
      if (url.origin !== hosted) return route.fallback()
      const asset = new URL(path + url.search, projectPagesWebOrigin)
      return fulfillPreviewAsset(route, asset.href)
    }
    if (path === '/api/user/organizations' && req.method() === 'GET') {
      return route.fulfill({ json: { organizations: [
        { public_id: organization, name: 'Fixture organization', role: 'owner', tier: 'local' },
      ] } })
    }
    if (!path.startsWith(base)) return route.fallback()
    if (req.method() !== 'GET') {
      unexpected.push(req.method() + ' ' + path)
      return route.fulfill({ status: 405, json: {} })
    }
    if (path === base) return route.fulfill({ json: { items: ['project_a', 'project_b'].map((id, i) => ({
      id, project_id: id, name: i ? 'Beta project' : 'Alpha project', working_location: 'cloud', status: 'active',
      membership_role: state.role, archived_at: null, local_path: null, pdo: { status: attached ? 'ready' : 'unattached' },
    })) } })
    reads.push(path)
    const empty = path.startsWith(base + '/project_b/')
    if (path.endsWith('/agent-definitions/builds')) return route.fulfill({ json: { can_manage: true,
      items: empty ? [] : [{ agent_id: agent.agent_id, label: agent.label, name: agent.name, revision_id: state.revision,
        harness_id: agent.harness_id, provider: agent.provider, description: agent.description }] } })
    if (path.endsWith('/agent-definitions/agent_a/build')) {
      if (state.error) return route.fulfill({ status: 503, json: { detail: 'private implementation error' } })
      if (state.legacy) return route.fulfill({ json: { ...agent, schema_version: 1, runtime_setup: undefined,
        model_preference: { mode: 'harness_default' } } })
      return route.fulfill({ json: { ...agent, project_public_id: state.project } })
    }
    if (path.endsWith('/harness-catalog')) return route.fulfill({ json: { scope: 'project', can_manage: true,
      items: empty ? [] : [{ harness_id: 'codex', title: 'Codex', enabled: true, version: 1, offer_version: 2,
        provider_key: 'openai', provider_label: 'OpenAI', setup: { id: setupId, model_id: 'original-model' } }] } })
    if (path.endsWith('/library/assets')) return route.fulfill({ json: { items: empty ? [] : [
      { id: 'f1', project_id: 'project_a', organization_public_id: organization, status: 'ready',
        filename: 'brief.txt', mime_type: 'text/plain', byte_size: file.length },
      { id: 'f2', project_id: 'project_b', organization_public_id: organization, status: 'ready', filename: 'other.txt' },
    ] } })
    if (path === base + '/project_a/library/assets/f1/content') return route.fulfill({ contentType: 'text/plain', body: file })
    if (!attached || !path.includes('/workspace/')) unexpected.push(path)
    return route.fallback()
  })
  return { state, reads, unexpected, fixture }
}

test('owner reads the current cloud definition, linked setup and file without a working folder', async ({ page }, info) => {
  const { reads, unexpected, fixture } = await install(page)
  await page.goto(hosted + libraryRoute())
  const tree = page.getByRole('navigation', { name: 'Cloud storage' })
  const preview = page.getByRole('region', { name: 'Cloud preview' })
  await expect(tree.getByText('Project configuration', { exact: true })).toBeVisible()
  await expect(preview).toContainText('Alpha project')
  await expect(tree.getByText('other.txt')).toHaveCount(0)
  await tree.getByRole('button', { name: /Astra/ }).click()
  await expect(preview).toContainText(agent.instructions)
  await expect(preview).toContainText(setupId)
  await expect(preview).toContainText('agent.json')
  await expect(preview).toContainText('original-model')
  await page.screenshot({ path: info.outputPath('project-configuration.png') })
  await tree.getByRole('button', { name: /Codex/ }).click()
  await expect(preview).toContainText('original-model')
  await expect(preview).toContainText(setupId)
  await tree.getByRole('button', { name: 'brief.txt' }).click()
  await expect(preview).toContainText(file.trim())
  await expect(page.getByRole('button', { name: /^(upload|delete|new file|rename|save|edit)/i })).toHaveCount(0)
  await page.reload()
  await tree.getByRole('button', { name: /Astra/ }).click()
  await expect(preview).toContainText(agent.instructions)
  expect(reads.filter(path => path.endsWith('/agent_a/build'))).toHaveLength(2)
  expect(unexpected).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

test('empty cloud project on localhost has no stale selections or local file calls', async ({ page }) => {
  const { reads, unexpected } = await install(page)
  await page.goto(projectPagesWebOrigin + libraryRoute())
  await page.getByRole('button', { name: /Astra/ }).click()
  await expect(page.getByText(agent.instructions, { exact: false })).toBeVisible()
  await page.evaluate(href => { history.pushState({}, '', href); dispatchEvent(new PopStateEvent('popstate')) }, libraryRoute('project_b'))
  await expect(page.getByText('No saved agents')).toBeVisible()
  await expect(page.getByText('No project files')).toBeVisible()
  await expect(page.getByText('No linked setups')).toBeVisible()
  await expect(page.getByText(agent.instructions, { exact: false })).toHaveCount(0)
  expect(reads.some(path => path.includes('project_b/agent-definitions/agent_a/'))).toBe(false)
  expect(unexpected).toEqual([])
})

test('rejects an unrelated or mismatched revision and recovers after a failed read', async ({ page }) => {
  const { state } = await install(page)
  state.project = 'project_b'
  await page.goto(hosted + libraryRoute())
  const preview = page.getByRole('region', { name: 'Cloud preview' })
  await page.getByRole('button', { name: /Astra/ }).click()
  await expect(preview).toContainText('Refresh')
  await expect(preview).not.toContainText(agent.instructions)
  state.project = 'project_a'
  state.revision = 'rev_2'
  await page.reload()
  await page.getByRole('button', { name: /Astra/ }).click()
  await expect(preview).toContainText('Refresh')
  await expect(preview).not.toContainText(agent.instructions)
  state.revision = revision
  state.error = true
  await page.reload()
  await page.getByRole('button', { name: /Astra/ }).click()
  await expect(preview).toContainText('could not be opened')
  await expect(preview).not.toContainText('private implementation error')
  state.error = false
  await page.getByRole('button', { name: 'Refresh cloud storage' }).click()
  await expect(preview).toContainText(agent.instructions)
})

test('a non-owner cannot open the owner tree', async ({ page }) => {
  const { reads } = await install(page, 'viewer')
  await page.goto(hosted + libraryRoute())
  await expect(page.getByText(/Only the project owner/)).toBeVisible()
  expect(reads).toEqual([])
})

test('refresh removes the open definition when the owner role changes', async ({ page }) => {
  const { state } = await install(page)
  await page.goto(hosted + libraryRoute())
  await page.getByRole('button', { name: /Astra/ }).click()
  await expect(page.getByRole('region', { name: 'Cloud preview' })).toContainText(agent.instructions)
  state.role = 'editor'
  await page.getByRole('button', { name: 'Refresh cloud storage' }).click()
  await expect(page.getByText(/Only the project owner/)).toBeVisible()
  await expect(page.getByText(agent.instructions, { exact: false })).toHaveCount(0)
})

test('earlier definitions expose the revision without inferring an R2 path', async ({ page }) => {
  const { state } = await install(page)
  state.legacy = true
  await page.goto(hosted + libraryRoute())
  await page.getByRole('button', { name: /Astra/ }).click()
  const preview = page.getByRole('region', { name: 'Cloud preview' })
  await expect(preview).toContainText(agent.instructions)
  await expect(preview).toContainText(revision)
  await expect(preview).not.toContainText('agents/agent_a/')
})

test('an attached folder remains separately reachable', async ({ page }) => {
  const { reads } = await install(page, 'owner', true)
  await page.goto(projectPagesWebOrigin + libraryRoute())
  await expect(page.getByText('Project configuration', { exact: true })).toBeVisible()
  expect(reads.some(path => path.includes('/workspace/'))).toBe(false)
  await page.getByRole('button', { name: 'Working folder', exact: true }).click()
  await expect(page.getByTestId('project-files-list')).toBeVisible()
  await page.getByRole('button', { name: 'Cloud storage', exact: true }).click()
  await expect(page.getByText('Project configuration', { exact: true })).toBeVisible()
})
