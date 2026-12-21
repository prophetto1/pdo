import { expect, test, type Page, type Route } from '@playwright/test'
import { fulfillPreviewAsset } from './support/preview-asset'

declare const process: { env: Record<string, string | undefined> }

// Self-contained hosted/loopback fixture for the Skill Hub detail dialog.
// The bundle runs at a non-loopback origin (hosted) or at the local web origin;
// every API call is answered here, no database or service is contacted.
const organization = 'org_fixture'
const projectPagesWebOrigin = process.env.PDO_PROJECT_PAGES_WEB_ORIGIN ?? 'http://127.0.0.1:8816'
const host = 'https://project.pdo.test'
const project = '/api/o/' + organization + '/projects/project_a/'
const projectList = '/api/o/' + organization + '/projects'
const skillsPath = '/o/' + organization + '/p/project_a/skills'
const skillsRoute = host + skillsPath
const skillId = 'skill_fixture'
const versionOne = {
  id: 'version_1', project_skill_id: skillId, version_seq: 1, version: '0.1.0', package_type: 'markdown',
  content: '# Citation check\n', content_sha256: 'a'.repeat(64), frontmatter: {}, changelog: 'First version',
  created_by_user_id: 'user_fixture', created_at: '2026-12-01T00:00:00Z',
}
const versionTwo = {
  ...versionOne, id: 'version_2', version_seq: 2, version: '0.2.0', changelog: 'Second version',
  created_at: '2026-12-02T00:00:00Z',
}
const bob = {
  agent_id: 'agent_bob', revision_id: 'revision-1', name: 'bob', label: 'Bob researcher',
  harness_id: 'codex', provider: 'openai', description: 'Legal research agent',
}
const kelly = {
  agent_id: 'agent_kelly', revision_id: 'revision-1', name: 'kelly', label: 'Kelly secretary',
  harness_id: 'claude-code', provider: 'harness-default', description: 'Scheduling agent',
}
const localAgent = {
  id: 'definition_local', organization_public_id: organization, project_id: 'project_a',
  public_id: 'agent_local', name: 'local-agent', label: 'Local agent', description: '', role: 'worker',
  agent_type: 'project-agent', permissions: [], capabilities: [], tools: [], skills: [], restrictions: [],
  provider: 'codex', connection_id: 'legacy', connection_kind: 'legacy', model: 'fixture',
  harness_id: 'legacy', lifecycle_state: 'published', created_at: 0, updated_at: 0,
  manifest_sha256: 'a'.repeat(64),
}

function projectItem(id: string, name: string, workingLocation: string, localPath: string | null) {
  return {
    id: 'row-' + id, project_id: id, name, description: '', goals: '', local_path: localPath,
    archived_at: null, asset_count: 0, chat_count: 0, created_at: '2026-12-02T00:00:00Z',
    updated_at: '2026-12-02T00:00:00Z', is_default: id === 'project_a', membership_role: 'owner',
    sort_order: 0, status: 'active', working_location: workingLocation,
    pdo: {
      status: localPath ? 'ready' : 'unattached', initialized: Boolean(localPath), schema_version: 1,
      agent_count: 0, error_code: null,
    },
  }
}

async function install(page: Page, flags: {
  viewer?: boolean; empty?: boolean; rosterFailsOnce?: boolean; detailFails?: boolean
  noVersions?: boolean; workingLocation?: 'cloud' | 'computer' | 'unassigned'
} = {}) {
  const installs: Array<Record<string, unknown>> = []
  const uninstalls: string[] = []
  const legacyRoster: string[] = []
  const cloudRoster: string[] = []
  const unexpected: string[] = []
  let publishedVersionTwo = false
  let rosterBlocked = Boolean(flags.rosterFailsOnce)
  let detailBlocked = Boolean(flags.detailFails)
  let installations: Array<Record<string, unknown>> = []

  const account = {
    user: { id: 'viewer_a', email: 'viewer_a@example.test', display_name: 'viewer_a' },
    organization: { public_id: organization, name: 'Fixture organization', tier: 'local' },
    project: { project_id: 'project_a', name: 'Alpha project' },
    default_route: `/o/${organization}/projects`,
  }

  const skill = () => ({
    id: skillId, organization_id: organization, project_id: 'project_a', slug: 'citation-check',
    name: 'Citation check', summary: 'Verifies citations against the primary source.', category: 'research',
    tags: ['citation-probe'], status: 'active',
    latest_version_id: flags.noVersions ? null : publishedVersionTwo ? versionTwo.id : versionOne.id,
    latest_version: flags.noVersions ? null : publishedVersionTwo ? versionTwo : versionOne,
    created_by_user_id: 'user_fixture', created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
  })

  async function api(route: Route) {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    if (path === '/api/user/account' && method === 'GET') return route.fulfill({ json: account })
    if (path === '/api/user/organizations' && method === 'GET') {
      return route.fulfill({ json: { organizations: [
        { ...account.organization, role: flags.viewer ? 'viewer' : 'owner' },
      ] } })
    }
    if (path === '/api/user/active-context' && method === 'PATCH') return route.fulfill({ json: account })
    if (path === '/api/themes') return route.fulfill({ json: { items: [], selected_theme: 'night' } })
    if (path === '/api/settings') return route.fulfill({ json: { selected_theme: 'night' } })
    if (new RegExp('^/api/organizations/' + organization + '/projects/[^/]+/local-runtime-bindings$').test(path)) {
      return route.fulfill({
        json: {
          items: [], can_manage: true, enrollment_available: false, allow_insecure_loopback: true,
          observed_at: new Date().toISOString(), stale_after_seconds: 30,
        },
      })
    }
    if (path === projectList && method === 'GET') {
      const location = flags.workingLocation ?? 'cloud'
      const localPath = location === 'computer' ? 'C:/fixture' : null
      return route.fulfill({
        json: {
          items: [projectItem('project_a', 'Alpha project', location, localPath),
            projectItem('project_b', 'Beta project', location, localPath)],
        },
      })
    }
    if (path === project + 'skills') return route.fulfill({ json: { items: [skill()], limit: 100, offset: 0 } })
    if (path === project + 'skills/' + skillId) {
      if (detailBlocked) {
        return route.fulfill({ status: 503, json: { detail: { message: 'Current assignments unavailable.' } } })
      }
      return route.fulfill({ json: { ...skill(), installations } })
    }
    if (path === project + 'skills/' + skillId + '/versions') {
      return route.fulfill({ json: { items: flags.noVersions ? [] : publishedVersionTwo ? [versionTwo, versionOne] : [versionOne] } })
    }
    if (path === project + 'skills/' + skillId + '/install' && method === 'POST') {
      const body = request.postDataJSON()
      installs.push(body)
      installations = [{
        id: 'installation_1', project_skill_id: skillId, skill_version_id: body.version_id,
        agent_definition_id: 'internal_' + body.agent_public_id, agent_public_id: body.agent_public_id,
        state: 'installed', installed_by_user_id: 'user_fixture', installed_at: '2026-12-16T00:00:00Z',
        updated_at: null,
      }]
      return route.fulfill({ status: 201, json: installations[0] })
    }
    if (path.startsWith(project + 'skills/' + skillId + '/install/') && method === 'DELETE') {
      const agentPublicId = path.slice((project + 'skills/' + skillId + '/install/').length)
      uninstalls.push(agentPublicId)
      installations = []
      return route.fulfill({ json: { skill_id: skillId, agent_public_id: agentPublicId, uninstalled: true } })
    }
    if (path === project + 'agent-definitions/builds' && method === 'GET') {
      cloudRoster.push(url.pathname)
      if (rosterBlocked) {
        return route.fulfill({ status: 503, json: { detail: { code: 'agent_build.unavailable', message: 'Roster unavailable. Please retry.' } } })
      }
      return route.fulfill({ json: { items: flags.empty ? [] : [bob, kelly], can_manage: !flags.viewer } })
    }
    if (path === project + 'agent-definitions' && method === 'GET') {
      legacyRoster.push(url.pathname)
      if (flags.workingLocation === 'computer') return route.fulfill({ json: { items: [localAgent] } })
      return route.fulfill({ status: 403, json: { detail: 'repository agent operations require the loopback runtime' } })
    }
    unexpected.push(`${method} ${path}`)
    return route.fulfill({ status: 404, json: { detail: 'Unhandled fixture endpoint' } })
  }

  await page.routeWebSocket('**/ws**', (socket) => { socket.close() })
  await page.route(host + '/**', async (route) => {
    const url = new URL(route.request().url())
    const asset = new URL(url.pathname + url.search, projectPagesWebOrigin)
    return fulfillPreviewAsset(route, asset.href)
  })
  await page.route('**/api/**', api)
  return {
    installs, uninstalls, legacyRoster, cloudRoster, unexpected,
    publishVersionTwo: () => { publishedVersionTwo = true },
    allowRoster: () => { rosterBlocked = false },
    allowDetail: () => { detailBlocked = false },
  }
}

async function openDialog(page: Page, url = skillsRoute) {
  await page.goto(url)
  await page.getByRole('button', { name: /Citation check/ }).click()
  return page.getByRole('dialog')
}

test.afterEach(async ({ page }) => { await page.unrouteAll({ behavior: 'wait' }) })

test('hosted skill assignment lists the cloud roster and pins the assigned version', async ({ page }) => {
  const state = await install(page)
  const dialog = await openDialog(page)

  await expect(dialog.getByText('Bob researcher')).toBeVisible()
  await expect(dialog.getByText('Kelly secretary')).toBeVisible()
  await expect(dialog.getByText('codex · openai')).toBeVisible()
  await expect(dialog.getByText('claude-code', { exact: true })).toBeVisible()
  expect(state.legacyRoster).toEqual([])
  expect(state.cloudRoster.length).toBeGreaterThan(0)

  await dialog.getByRole('button', { name: 'Add', exact: true }).first().click()
  await expect(dialog.getByText('Assigned v0.1.0')).toBeVisible()
  expect(state.installs[0]).toEqual({ agent_public_id: 'agent_bob', version_id: versionOne.id })
  expect(state.legacyRoster).toEqual([])

  state.publishVersionTwo()
  await page.reload()
  const reopened = await openDialog(page)
  await expect(reopened.getByText('Assigned v0.1.0')).toBeVisible()
  await expect(reopened.getByText('v0.2.0').first()).toBeVisible()
  await expect(reopened.getByText('Assigned v0.2.0')).toHaveCount(0)

  await reopened.getByRole('button', { name: 'Remove' }).click()
  await expect(reopened.getByRole('button', { name: 'Add', exact: true })).toHaveCount(2)
  expect(state.uninstalls).toEqual(['agent_bob'])
  expect(state.unexpected).toEqual([])
})

test('hosted viewer sees the roster without assignment controls', async ({ page }) => {
  const state = await install(page, { viewer: true })
  const dialog = await openDialog(page)
  await expect(dialog.getByText('Bob researcher')).toBeVisible()
  await expect(dialog.getByRole('button', { name: 'Add', exact: true })).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: 'Remove' })).toHaveCount(0)
  expect(state.legacyRoster).toEqual([])
})

test('hosted roster error offers a real retry and empty roster has its own state', async ({ page }) => {
  const state = await install(page, { rosterFailsOnce: true })
  const dialog = await openDialog(page)
  await expect(dialog.getByText('Could not load project agents')).toBeVisible()
  state.allowRoster()
  await dialog.getByRole('button', { name: 'Retry', exact: true }).click()
  await expect(dialog.getByText('Bob researcher')).toBeVisible()
  expect(state.legacyRoster).toEqual([])
  await dialog.getByRole('button', { name: 'Close' }).last().click()

  await page.unrouteAll({ behavior: 'wait' })
  await install(page, { empty: true })
  const emptyDialog = await openDialog(page)
  await expect(emptyDialog.getByText('This project has no agents yet.')).toBeVisible()
})

test('loopback cloud project keeps the cloud roster', async ({ page }) => {
  const state = await install(page, { workingLocation: 'cloud' })
  const dialog = await openDialog(page, projectPagesWebOrigin + skillsPath)
  await expect(dialog.getByText('Bob researcher')).toBeVisible()
  expect(state.cloudRoster.length).toBeGreaterThan(0)
  expect(state.legacyRoster).toEqual([])
})

test('loopback working-folder project uses the same cloud roster', async ({ page }) => {
  const state = await install(page, { workingLocation: 'computer' })
  const dialog = await openDialog(page, projectPagesWebOrigin + skillsPath)
  await expect(dialog.getByText('Bob researcher')).toBeVisible()
  await expect(dialog.getByText('Local agent')).toHaveCount(0)
  expect(state.legacyRoster).toEqual([])
  expect(state.cloudRoster.length).toBeGreaterThan(0)
})

test('hosted Add waits for a successful skill detail read and offers a retry', async ({ page }) => {
  const state = await install(page, { detailFails: true })
  const dialog = await openDialog(page)
  await expect(dialog.getByText('Bob researcher')).toBeVisible()
  await expect(dialog.getByText('Could not load current assignments')).toBeVisible()
  await expect(dialog.getByRole('button', { name: 'Add', exact: true })).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: 'Remove' })).toHaveCount(0)

  state.allowDetail()
  await dialog.getByRole('button', { name: 'Retry assignments' }).click()
  await expect(dialog.getByRole('button', { name: 'Add', exact: true })).toHaveCount(2)
})

test('hosted skill without a version keeps Add disabled with a reason', async ({ page }) => {
  const state = await install(page, { noVersions: true })
  const dialog = await openDialog(page)
  await expect(dialog.getByText('Bob researcher')).toBeVisible()
  await expect(dialog.getByText('Publish a version before assigning this skill.')).toBeVisible()
  await expect(dialog.getByRole('button', { name: 'Add', exact: true }).first()).toBeDisabled()
  expect(state.installs).toEqual([])
})

test('loopback project without a working folder uses the cloud roster', async ({ page }) => {
  const state = await install(page, { workingLocation: 'unassigned' })
  const dialog = await openDialog(page, projectPagesWebOrigin + skillsPath)
  await expect(dialog.getByText('Bob researcher')).toBeVisible()
  expect(state.legacyRoster).toEqual([])
  expect(state.cloudRoster.length).toBeGreaterThan(0)
})
