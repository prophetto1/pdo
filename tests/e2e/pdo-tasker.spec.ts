import { randomUUID } from 'node:crypto'
import { join } from 'node:path'
import { expect, test, type APIRequestContext } from '@playwright/test'

const owner = 'owner@pdo-tasker.test'
const viewer = 'viewer@pdo-tasker.test'
const api = process.env.PDO_TASKER_AUTHORITY_ORIGIN ?? ''
const tasker = process.env.VITE_PDO_TASKER_ORIGIN ?? ''
const web = process.env.PDO_E2E_BASE_URL ?? ''
const org = process.env.PDO_TASKER_TEST_ORGANIZATION ?? ''
const project = process.env.PDO_TASKER_TEST_PROJECT ?? ''
const otherOrg = process.env.PDO_TASKER_TEST_OTHER_ORGANIZATION ?? ''
const otherProject = process.env.PDO_TASKER_TEST_OTHER_PROJECT ?? ''
const password = process.env.PDO_TASKER_TEST_PASSWORD ?? ''
const scopeHeaders = { Origin: web, 'X-Lia-Organization-Public-Id': org, 'X-Lia-Project-Public-Id': project }
const projectPath = `/o/${org}/p/${project}`
const taskPath = `${tasker}/api/o/${org}/projects/${project}/tasks`
const mintPath = `${api}/api/o/${org}/projects/${project}/tasker/authorization-codes`

test.skip(!password, 'Run the PDO Tasker Supabase verification runner to start this lane.')
test.setTimeout(240_000)

async function login(request: APIRequestContext, email: string) {
  const auth = await request.post(`${api}/auth/login`, { data: { email, password }, headers: { Origin: web } })
  expect(auth.status(), 'PDO browser login').toBe(200)
  const csrf = auth.headers()['x-csrf-token']
  expect(csrf).toBeTruthy()
  return csrf
}

async function exchange(request: APIRequestContext, csrf: string) {
  const issued = await request.post(mintPath, { headers: { Origin: web, 'X-CSRF-Token': csrf } })
  expect(issued.status()).toBe(201)
  const { authorization_code } = await issued.json()
  const session = await request.post(`${tasker}/api/auth/exchange`, {
    headers: { Origin: web },
    data: { authorizationCode: authorization_code, client: 'browser' },
  })
  expect(session.status()).toBe(200)
  expect(session.headers()['set-cookie']).toContain('HttpOnly')
  expect(await session.json()).not.toHaveProperty('sessionToken')
  return authorization_code
}

test('signed-in PDO opens Issues and the real Tasks workspace, creates a task, and reopens it', async ({ page }) => {
  const evidence = process.env.PDO_TASKER_EVIDENCE_DIR!
  const realtimeUpdates = new Set<string>()
  page.on('websocket', (socket) => {
    if (new URL(socket.url()).pathname !== `/api/ws/${project}`) return
    socket.on('framereceived', ({ payload }) => {
      try {
        const event = JSON.parse(String(payload))
        if (event.type === 'TASK_UPDATED' && event.projectId === project) realtimeUpdates.add(event.taskId)
      } catch {
        // Keepalive frames do not carry task updates.
      }
    })
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  const csrf = await login(page.context().request, owner)
  const setTheme = async (theme: 'day' | 'night') => {
    const response = await page.context().request.patch(`${api}/api/settings`, {
      headers: { Origin: web, 'X-CSRF-Token': csrf },
      data: { selected_theme: theme },
    })
    expect(response.status()).toBe(200)
  }
  await setTheme('day')
  await page.goto(`${projectPath}/issues`)
  const rail = page.getByRole('navigation', { name: 'Project navigation' })
  await expect(rail.getByRole('link', { name: 'Issues', exact: true })).toBeVisible()
  await expect(page.locator('[data-page-frame="project-issues"]')).toBeVisible()
  await rail.getByRole('link', { name: 'Tasks', exact: true }).click()
  const board = page.locator('[data-tasker-board]').first()
  const workbenchFailure = page.getByRole('alertdialog', { name: 'Workbench error' })
  await expect(board.or(workbenchFailure)).toBeVisible({ timeout: 90_000 })
  await expect(board, await workbenchFailure.textContent({ timeout: 1_000 }).catch(() => null) ?? undefined).toBeVisible()
  await expect(page.locator('html')).not.toHaveClass(/(?:^|\s)dark(?:\s|$)/)
  await page.screenshot({ path: join(evidence, 'pdo-tasker-board.png') })
  await page.getByRole('button', { name: 'List view' }).click()
  await expect(page).toHaveURL(/\?view=list$/)
  await page.getByRole('button', { name: 'Board view' }).click()
  await expect(page).toHaveURL(new RegExp(`${projectPath}/tasks$`))
  await expect(board).toBeVisible()
  await page.getByRole('button', { name: /^(new|create|add) task$/i }).first().click()
  const dialog = page.getByRole('dialog', { name: /new task/i })
  await expect(dialog).toBeVisible()
  await page.screenshot({ path: join(evidence, 'pdo-tasker-new-task.png') })
  await dialog.getByPlaceholder('Task title', { exact: true }).fill('PDO browser task')
  const created = page.waitForResponse((response) => response.url() === taskPath &&
    response.request().method() === 'POST')
  await dialog.getByRole('button', { name: /^(create task|create)$/i }).last().click()
  const createdResponse = await created
  expect(createdResponse.status()).toBe(201)
  const task = await createdResponse.json()
  expect(task.title).toBe('PDO browser task')
  const cardTitle = board.getByText('PDO browser task', { exact: true }).first()
  await expect(cardTitle).toBeVisible()
  const destination = board.locator('[data-tasker-board-column]').filter({ hasText: /In Progress/ }).first()
  const titleBox = await cardTitle.boundingBox()
  const targetBox = await destination.boundingBox()
  expect(titleBox).not.toBeNull()
  expect(targetBox).not.toBeNull()
  const from = titleBox!
  const to = targetBox!
  const moved = page.waitForResponse((response) => response.request().method() === 'PATCH' &&
    response.url() === `${taskPath}/${task.id}`, { timeout: 15_000 })
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2)
  await page.mouse.down()
  await page.mouse.move(from.x + from.width / 2 + 16, from.y + from.height / 2, { steps: 5 })
  await page.mouse.move(to.x + to.width / 2, to.y + to.height * 0.7, { steps: 17 })
  await page.mouse.up()
  const moveResponse = await moved
  expect(moveResponse.status()).toBe(200)
  expect((await moveResponse.json()).status).toBe('in-progress')
  await expect(destination.getByText('PDO browser task', { exact: true })).toBeVisible()
  await expect.poll(() => realtimeUpdates.has(task.id), { timeout: 15_000 }).toBe(true)
  await page.goto(`${projectPath}/tasks/task/${task.id}`)
  const detail = page.locator('[data-tasker-surface-view="expanded"]')
  await expect(detail).toBeVisible({ timeout: 35_000 })
  await expect(detail.getByText('PDO browser task', { exact: true }).first()).toBeVisible({ timeout: 25_000 })
  await page.reload()
  await expect(detail.getByText('PDO browser task', { exact: true }).first()).toBeVisible({ timeout: 35_000 })
  await setTheme('night')
  await page.goto(`${projectPath}/tasks`)
  await expect(page.locator('html')).toHaveClass(/(?:^|\s)dark(?:\s|$)/, { timeout: 30_000 })
  await expect(board).toBeVisible({ timeout: 35_000 })
  await page.screenshot({ path: join(evidence, 'pdo-tasker-board-night.png') })
  for (const view of ['backlog', 'calendar', 'gantt']) {
    await page.getByRole('button', { name: new RegExp(`^${view} page$`, 'i') }).click()
    await expect(page).toHaveURL(new RegExp(`view=${view}$`))
    const surface = page.locator(`[data-tasker-surface-view="${view}"]`)
    await expect(surface).toBeVisible()
    await expect(surface.getByRole('group', { name: 'Task pages' })).toBeVisible({ timeout: 25_000 })
    await expect(surface.getByText('Tasks could not load.', { exact: true })).toHaveCount(0)
  }
  await rail.getByRole('link', { name: 'Issues', exact: true }).click()
  await expect(page.locator('[data-page-frame="project-issues"]')).toBeVisible()
  await page.setViewportSize({ width: 420, height: 880 })
  await page.goto(`${projectPath}/tasks`)
  await expect(board).toBeVisible({ timeout: 35_000 })
  await expect.poll(() => page.evaluate(() =>
    document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await page.screenshot({ path: join(evidence, 'pdo-tasker-board-narrow.png') })
})

test('direct service keeps command receipts and enforces scope, origin, viewer access and logout', async ({ browser }) => {
  const context = await browser.newContext()
  const request = context.request
  const csrf = await login(request, owner)
  const code = await exchange(request, csrf)
  const command = randomUUID()
  const payload = { title: 'PDO receipt verification' }
  const writable = { ...scopeHeaders, 'Idempotency-Key': command }
  const created = await request.post(taskPath, { headers: writable, data: payload })
  expect(created.status()).toBe(201)
  const task = await created.json()
  const read = await request.get(`${taskPath}/${task.id}`, { headers: scopeHeaders })
  expect(read.status()).toBe(200)
  expect((await read.json()).title).toBe(payload.title)
  const repeated = await request.post(taskPath, { headers: writable, data: payload })
  expect(repeated.status()).toBe(201)
  expect(repeated.headers()['idempotency-replayed']).toBe('true')
  expect((await repeated.json()).id).toBe(task.id)
  const receipt = await request.get(`${taskPath}/commands/${command}`, { headers: scopeHeaders })
  expect(receipt.status()).toBe(200)
  const changed = await request.patch(`${taskPath}/${task.id}`, {
    data: { title: 'PDO task updated' }, headers: { ...writable, 'Idempotency-Key': randomUUID() },
  })
  expect(changed.status()).toBe(200)
  const activity = await request.get(`${taskPath}/${task.id}/activity`, { headers: scopeHeaders })
  expect(activity.status()).toBe(200)
  expect((await activity.json()).items.length).toBeGreaterThan(0)
  const comment = await request.post(`${tasker}/api/activity/comment`, {
    headers: scopeHeaders, data: { taskId: task.id, comment: 'A PDO Tasker comment.' },
  })
  expect(comment.status()).toBe(200)
  const crossProject = await request.get(`${tasker}/api/o/${otherOrg}/projects/${otherProject}/tasks/board`, {
    headers: scopeHeaders,
  })
  expect(crossProject.status()).toBe(404)
  const invalidOrigin = await request.post(taskPath, { data: payload, headers: { ...writable, Origin: 'https://elsewhere.example' } })
  expect(invalidOrigin.status()).toBe(403)
  const repeatedExchange = await request.post(`${tasker}/api/auth/exchange`, {
    headers: { Origin: web }, data: { authorizationCode: code, client: 'browser' },
  })
  expect(repeatedExchange.status()).toBe(401)
  expect((await request.post(`${api}/auth/logout`, { headers: { Origin: web, 'X-CSRF-Token': csrf } })).ok()).toBeTruthy()
  expect((await request.get(`${taskPath}/board`, { headers: scopeHeaders })).status()).toBe(401)
  await context.close()

  const readonly = await browser.newContext()
  const viewerCsrf = await login(readonly.request, viewer)
  await exchange(readonly.request, viewerCsrf)
  expect((await readonly.request.get(`${taskPath}/board`, { headers: scopeHeaders })).status()).toBe(200)
  const viewerWrite = await readonly.request.post(taskPath, { data: payload, headers: { ...writable, 'Idempotency-Key': randomUUID() } })
  expect(viewerWrite.status()).toBe(403)
  await readonly.close()
})
