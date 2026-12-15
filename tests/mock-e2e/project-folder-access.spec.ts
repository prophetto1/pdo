import { expect, test, type Page } from '@playwright/test'

const hostedOrigin = 'https://pdo-folder.test'
const org = 'org_folder'
const project = 'project_folder'
const email = 'folder@example.test'
const projects = `/o/${org}/projects`
const projectFiles = `/o/${org}/p/${project}/library`
const runtimeAccessPath = '/api/local-runtime/access'

async function fixture(page: Page, webOrigin: string, access: Promise<number>) {
  const folderRequests: string[] = []
  const account = {
    user: { id: 'folder-viewer', email, display_name: 'Folder tester' },
    organization: { public_id: org, name: 'Folder org', tier: 'local' },
    project: { project_id: project, name: 'Saved project' },
    default_route: projects,
  }
  // Serve this checkout's frontend at a hosted origin without contacting a public host.
  await page.route(hostedOrigin + '/**', async (route) => {
    const url = new URL(route.request().url())
    const response = await page.request.get(new URL(url.pathname + url.search, webOrigin).href)
    await route.fulfill({ response })
  })
  await page.route('**/api/**', async (route) => {
    const { pathname } = new URL(route.request().url())
    if (pathname === '/api/user/account' || pathname === '/api/user/active-context')
      return route.fulfill({ json: account })
    if (pathname === runtimeAccessPath) {
      const status = await access
      return route.fulfill({ status, json: status === 200 ? { allowed: true, scope: 'local-runtime', email } : { detail: 'Folder access unavailable' } })
    }
    if (pathname === `/api/o/${org}/projects` && route.request().method() === 'GET') {
      return route.fulfill({ json: { items: [{
        project_id: project, name: 'Saved project', local_path: null,
        created_at: '2026-12-06T00:00:00Z', updated_at: '2026-12-06T00:00:00Z',
        membership_role: 'owner', pdo: { status: 'unattached', initialized: false },
      }] } })
    }
    if (pathname.endsWith('/pick-folder') || pathname.endsWith('/folder-plan')) {
      folderRequests.push(pathname)
      if (pathname.endsWith('/pick-folder')) return route.fulfill({ json: { cancelled: true } })
      return route.fulfill({ status: 400, json: { detail: 'Fixture folder plan' } })
    }
    return route.fulfill({ json: { items: [] } })
  })
  return folderRequests
}

test('hosted New Project stays in its organization when local folders are unavailable', async ({ page, baseURL }) => {
  const requests = await fixture(page, baseURL!, Promise.resolve(200))
  await page.goto(hostedOrigin + projects + '/new')
  const dialog = page.getByTestId('select-working-folder-dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('heading', { name: 'New project' })).toBeVisible()
  await expect(dialog).toContainText('Selecting a folder on your computer is unavailable in hosted PDO.')
  await expect(dialog.getByRole('link')).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: /browse|paste/i })).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Close' }).click()
  await expect(dialog).toHaveCount(0)
  expect(new URL(page.url()).origin).toBe(hostedOrigin)
  expect(page.context().pages()).toHaveLength(1)
  expect(requests).toEqual([])
})

test('an existing hosted project opens its own Project Files', async ({ page, baseURL }) => {
  const requests = await fixture(page, baseURL!, Promise.resolve(403))
  await page.goto(hostedOrigin + projects)
  await page.getByRole('row', { name: /Saved project/ }).getByRole('button', { name: 'Working folder' }).click()
  const dialog = page.getByTestId('select-working-folder-dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('Folder access from hosted PDO is unavailable.')
  await expect(dialog.getByRole('link')).toHaveCount(1)
  const link = dialog.getByRole('link', { name: 'Open Project Files' })
  await expect(link).toHaveAttribute('href', projectFiles)
  await expect(dialog.getByRole('button', { name: /browse|paste/i })).toHaveCount(0)
  await link.click()
  await expect(page).toHaveURL(hostedOrigin + projectFiles)
  expect(requests).toEqual([])
})

for (const status of [403, 503, 200]) {
  test(`local folder actions wait for operator access (${status})`, async ({ page, baseURL }) => {
    let completeAccess!: (status: number) => void
    const access = new Promise<number>((resolve) => { completeAccess = resolve })
    const requests = await fixture(page, baseURL!, access)
    try {
      await page.goto(projects + '/new', { waitUntil: 'domcontentloaded' })
      const dialog = page.getByTestId('select-working-folder-dialog')
      await expect(dialog).toBeVisible()
      const browse = dialog.getByRole('button', { name: 'Browse for project folder' })
      const paste = dialog.getByRole('button', { name: 'Or paste a folder path' })
      await expect(browse).toBeDisabled()
      await expect(paste).toBeDisabled()
      const response = page.waitForResponse((r) => new URL(r.url()).pathname === runtimeAccessPath)
      completeAccess(status)
      await response
      if (status !== 200) {
        await expect(dialog).toContainText(status === 403 ? 'The local runtime is required' : 'Folder access unavailable')
        await expect(browse).toBeDisabled()
        await expect(paste).toBeDisabled()
        expect(requests).toEqual([])
        return
      }
      await browse.click()
      await expect.poll(() => requests).toEqual(['/api/local-runtime/local-repositories/pick-folder'])
      await paste.click()
      await dialog.getByLabel('Absolute folder path').fill('C:/fixture/project')
      await dialog.getByRole('button', { name: 'Use pasted folder path' }).click()
      await expect.poll(() => requests).toEqual([
        '/api/local-runtime/local-repositories/pick-folder', `/api/o/${org}/projects/folder-plan`,
      ])
    } finally {
      completeAccess(status)
    }
  })
}
