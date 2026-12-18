import { expect, test, type Page } from '@playwright/test'
import { installProjectPagesFixture, organization, roomRoute } from './support/project-pages-fixture'

test.skip(!process.env.PDO_PROJECT_PAGES_RUN_DIR, 'Run with the PDO project-pages fixture.')

const projectRoute = `/o/${organization}/p/project_a`
const roomApi = `/api/o/${organization}/projects/project_a/sessions/room_fixture/chats/chat_fixture`
const pane = (page: Page) => page.locator('#dock')
const chat = (page: Page) => page.getByTestId('chat-conversation-column')
const threadList = (page: Page) => page.getByRole('navigation', { name: 'Project threads' })
const divider = (page: Page) => page.getByRole('separator', { name: 'Resize Work Dock' })

async function checkDesktopAlignment(page: Page, percent: number, openingWidth?: number) {
  await expect(divider(page)).toHaveAttribute('aria-valuenow', String(percent))
  const stage = await page.getByTestId('workspace-view').boundingBox()
  const work = await pane(page).boundingBox()
  const chatHeader = await chat(page).getByTestId('chat-column-tabs-row').boundingBox()
  const dockHeader = await pane(page).locator('.pdo-thread-dock-header').boundingBox()
  const chatColumn = await chat(page).boundingBox()
  expect(stage && work && dockHeader && chatHeader && chatColumn).toBeTruthy()
  expect(work!.width).toBeCloseTo(openingWidth ?? stage!.width * (percent / 100), 0)
  expect(dockHeader!.y).toBe(chatHeader!.y)
  expect(dockHeader!.height).toBe(chatHeader!.height)
  expect(chatHeader!.x + chatHeader!.width).toBeCloseTo(chatColumn!.x + chatColumn!.width, 0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(page.viewportSize()!.width)
}

test('Threads starts with a chooser, opens useful work, and restores the same conversation', async ({ page }, testInfo) => {
  const fixture = await installProjectPagesFixture(page, {
    chat: true, theme: 'night', browserScheme: 'dark',
    roomMessages: [{
      id: 7, uid: '113e6043-121e-418d-8bd4-133af410abc5', channel: 'general', type: 'message', sender: 'Quinn',
      text: [
        `[Open the project notes](${projectRoute}/project-files?asset=project_a-project_a-notes.txt)`,
        `[Open the shared browser](${projectRoute}/session/room_fixture/browser?chat=chat_fixture)`,
        '[External reference](https://example.invalid/reference)',
      ].join('\n\n'),
    }],
  })
  const notesText = 'PDO Work Dock fixture document.'
  let fileReads = 0
  await page.route(`**/api/o/${organization}/projects/project_a/library/assets/project_a-project_a-notes.txt/content`, (route) => {
    fileReads += 1
    return route.fulfill({ contentType: 'text/plain; charset=utf-8', body: notesText + '\n' })
  })
  const control: string[] = []
  const browser = { id: 'fixture-browser', title: 'Review tab', runtime: 'Fixture runtime', controller: 'runtime' }
  await page.route(`**${roomApi}/browser-tabs`, route => route.fulfill({ json: { items: [browser], can_control: true } }))
  await page.route(`**${roomApi}/browser-tabs/fixture-browser/frame`, route => route.fulfill({
    json: {
      ...browser,
      png: 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+XUakAAAAASUVORK5CYII=',
    },
  }))
  await page.route(`**${roomApi}/browser-tabs/fixture-browser/control`, route => {
    const { action } = route.request().postDataJSON()
    control.push(action)
    browser.controller = action === 'release' ? 'runtime' : 'you'
    return route.fulfill({ json: browser })
  })
  await page.goto(projectRoute + '/recent')
  await expect(page.getByText('Choose a thread to open the conversation.')).toBeVisible()
  await expect(threadList(page).getByRole('button', { name: 'New thread' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Expand navigation' })).toBeVisible()
  await expect(pane(page)).toHaveCount(0)
  await threadList(page).getByRole('link', { name: /Fixture room/ }).click()
  await expect(page).toHaveURL(roomRoute)
  const composer = chat(page).locator('textarea')
  await chat(page).getByRole('button', { name: 'Reply to Quinn', exact: true }).click()
  await composer.fill('@quinn Keep this reply in this thread.')
  await page.screenshot({ path: testInfo.outputPath('threads-entry.png') })

  const toggle = page.getByRole('button', { name: /^(Show|Hide) side panel$/ })
  await expect(toggle).toBeVisible()
  await expect(toggle).toHaveAccessibleName('Show side panel')
  expect(await toggle.evaluate(node => node.parentElement?.lastElementChild === node)).toBe(true)
  await toggle.click()
  await expect(toggle).toHaveAccessibleName('Hide side panel')
  await expect(threadList(page)).toBeVisible()
  await checkDesktopAlignment(page, 54, 736)
  await toggle.click()
  await expect(pane(page)).toHaveCount(0)
  await chat(page).getByRole('link', { name: 'Open the project notes', exact: true }).click()
  await expect(pane(page).getByTestId('project-file-preview')).toBeVisible()
  await expect(page).toHaveURL(roomRoute)
  await expect(pane(page).getByText(notesText, { exact: true })).toBeVisible()
  expect(fileReads).toBeGreaterThan(0)
  await page.screenshot({ path: testInfo.outputPath('threads-work-dock-night.png') })
  await chat(page).getByRole('link', { name: 'Open the shared browser', exact: true }).click()
  await expect(pane(page).getByRole('tab', { name: 'Review tab', exact: true })).toBeVisible()

  const browserWidth = (await pane(page).boundingBox())!.width
  const dockOptions = pane(page).getByRole('button', { name: 'Work Dock options', exact: true })
  await dockOptions.click()
  await page.getByRole('menuitem', { name: 'Full screen', exact: true }).click()
  await expect(page).toHaveURL(projectRoute + '/session/room_fixture/browser?chat=chat_fixture')
  await page.getByRole('button', { name: 'Close Browser fullscreen', exact: true }).click()
  await expect(page).toHaveURL(roomRoute)
  await expect(dockOptions).toBeFocused()
  await expect(pane(page).getByRole('tab', { name: 'Browser', exact: true })).toHaveAttribute('aria-selected', 'true')
  await expect.poll(async () => (await pane(page).boundingBox())?.width ?? 0).toBeCloseTo(browserWidth, 0)

  await pane(page).getByRole('button', { name: 'Take over' }).click()
  await expect.poll(() => control.includes('claim')).toBe(true)
  await pane(page).getByRole('button', { name: 'New canvas' }).click()
  await expect.poll(() => control.includes('release')).toBe(true)
  await pane(page).getByRole('textbox', { name: 'Notes' }).fill('First canvas draft')
  await pane(page).getByRole('button', { name: 'New canvas' }).click()
  await pane(page).getByRole('textbox', { name: 'Notes' }).fill('Second canvas draft')
  await pane(page).getByRole('tab', { name: 'Canvas 1' }).click()
  await expect(pane(page).getByRole('textbox', { name: 'Notes' })).toHaveValue('First canvas draft')
  await pane(page).getByRole('tab', { name: 'Canvas 2' }).click()
  await expect(pane(page).getByRole('textbox', { name: 'Notes' })).toHaveValue('Second canvas draft')

  await divider(page).press('ArrowLeft')
  await expect(divider(page)).toHaveAttribute('aria-valuenow', '56')
  const split = (await divider(page).boundingBox())!
  await page.mouse.move(split.x + split.width / 2, split.y + split.height / 2)
  await page.mouse.down()
  await page.mouse.move(split.x - 108, split.y + split.height / 2, { steps: 8 })
  await page.mouse.up()
  await expect.poll(async () => Number(await divider(page).getAttribute('aria-valuenow'))).toBeGreaterThan(58)
  const savedWidth = await divider(page).getAttribute('aria-valuenow')
  await pane(page).getByRole('button', { name: 'Work Dock options', exact: true }).click()
  await page.getByRole('menuitem', { name: 'Widen panel', exact: true }).click()
  await checkDesktopAlignment(page, 70)
  await expect(threadList(page)).toHaveCount(0)
  await chat(page).getByRole('button', { name: 'Show project threads' }).click()
  await expect(page.getByRole('dialog', { name: 'Threads', exact: true })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog', { name: 'Threads', exact: true })).toHaveCount(0)
  await pane(page).getByRole('button', { name: 'Work Dock options', exact: true }).click()
  await page.getByRole('menuitem', { name: 'Restore panel width', exact: true }).click()
  await expect(divider(page)).toHaveAttribute('aria-valuenow', savedWidth!)

  await page.getByRole('navigation', { name: 'Project navigation' }).getByRole('link', { name: 'Project Files', exact: true }).click()
  await expect(page).toHaveURL(projectRoute + '/project-files')
  await page.locator('[data-pdo-workspace-tab-link]').getByText('Threads', { exact: true }).click()
  await expect(page).toHaveURL(roomRoute)
  await expect(composer).toHaveValue('@quinn Keep this reply in this thread.')
  await expect(chat(page).getByRole('group', { name: 'Reply target', exact: true })).toContainText('Replying to Quinn')
  await expect(divider(page)).toHaveAttribute('aria-valuenow', savedWidth!)
  await expect(pane(page).getByRole('textbox', { name: 'Notes' })).toHaveValue('Second canvas draft')
  await pane(page).getByRole('button', { name: 'Close Canvas 2', exact: true }).click()
  await expect(pane(page).getByRole('textbox', { name: 'Notes' })).toHaveValue('First canvas draft')
  await toggle.click()
  await expect(pane(page)).toHaveCount(0)
  await expect(toggle).toHaveAccessibleName('Show side panel')
  await toggle.click()
  await expect(toggle).toHaveAccessibleName('Hide side panel')
  await expect(pane(page).getByRole('textbox', { name: 'Notes' })).toHaveValue('First canvas draft')
  await chat(page).getByRole('button', { name: 'External reference', exact: true }).click()
  await expect(page.locator('[data-streamdown="link-safety-modal"]')).toContainText('https://example.invalid/reference')
  expect(fixture.unexpected.filter(item => item.startsWith('pageerror'))).toEqual([])
})

test('Day at 1280px shows aligned chat and work headers at half width', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1280, height: 900 })
  await installProjectPagesFixture(page, { chat: true, theme: 'day' })
  await page.goto(roomRoute)
  await page.getByRole('button', { name: 'Show side panel', exact: true }).click()
  await checkDesktopAlignment(page, 50)
  await expect(threadList(page).getByRole('heading', { name: 'Threads', exact: true })).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('threads-work-dock-day.png') })
})

test('the phone work drawer releases focus to the header button and keeps the draft', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await installProjectPagesFixture(page, { chat: true })
  await page.goto(roomRoute)
  const composer = chat(page).locator('textarea')
  await composer.fill('Draft on phone')
  const toggle = page.getByRole('button', { name: /^(Show|Hide) side panel$/ })
  await toggle.click()
  await expect(page.getByRole('dialog', { name: 'Work Dock', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Close side panel', exact: true })).toBeVisible()
  await expect(divider(page)).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('threads-work-dock-phone.png') })
  await page.keyboard.press('Escape')
  await expect(pane(page)).toHaveCount(0)
  await expect(toggle).toBeFocused()
  await expect(composer).toHaveValue('Draft on phone')
})

test('the release cue wraps inside the 96px drag preview floor and Escape cancels', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await installProjectPagesFixture(page, { chat: true })
  await page.goto(roomRoute)
  await page.getByRole('button', { name: 'Show side panel', exact: true }).click()
  await expect(pane(page)).toBeVisible()
  const stageBox = await page.getByTestId('workspace-view').boundingBox()
  const handleBox = await divider(page).boundingBox()
  expect(stageBox && handleBox).toBeTruthy()
  const y = handleBox!.y + Math.min(handleBox!.height / 2, 240)
  await page.mouse.move(handleBox!.x + handleBox!.width / 2, y)
  await page.mouse.down()
  await page.mouse.move(stageBox!.x + stageBox!.width - 5 - handleBox!.width / 2, y, { steps: 8 })
  await expect.poll(async () => (await pane(page).boundingBox())?.width ?? 0).toBeCloseTo(96, 0)
  const cue = page.getByText('Release to hide', { exact: true }).first()
  await expect(cue).toBeVisible()
  const paneBox = await pane(page).boundingBox()
  const cueBox = await cue.boundingBox()
  expect(paneBox && cueBox).toBeTruthy()
  expect(cueBox!.x).toBeGreaterThanOrEqual(paneBox!.x)
  expect(cueBox!.x + cueBox!.width).toBeLessThanOrEqual(paneBox!.x + paneBox!.width)
  expect(await cue.evaluate(node => node.scrollWidth <= node.clientWidth && node.scrollHeight <= node.clientHeight + 1)).toBe(true)
  await page.keyboard.press('Escape')
  await expect(pane(page)).toBeVisible()
  await expect(cue).toHaveCount(0)
  await page.mouse.up()
  await expect(pane(page)).toBeVisible()
})

test('resizing the workspace during a wide drag cancels the preview at paired widths', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await installProjectPagesFixture(page, { chat: true })
  await page.goto(roomRoute)
  await page.getByRole('button', { name: 'Show side panel', exact: true }).click()
  await expect(pane(page)).toBeVisible()
  const stage = page.getByTestId('workspace-view')
  const stageBox = await stage.boundingBox()
  expect(stageBox).toBeTruthy()
  const handle = divider(page)
  const handleBox = await handle.boundingBox()
  expect(handleBox).toBeTruthy()
  const y = handleBox!.y + Math.min(handleBox!.height / 2, 240)
  await page.mouse.move(handleBox!.x + handleBox!.width / 2, y)
  await page.mouse.down()
  await page.mouse.move(stageBox!.x + stageBox!.width - 900 - handleBox!.width / 2, y, { steps: 8 })
  await expect.poll(async () => (await pane(page).boundingBox())?.width ?? 0).toBeCloseTo(900, 0)
  await expect(page.getByText('Release to hide', { exact: true })).toHaveCount(0)

  // Both widths remain paired desktop layouts, but the old 900px preview would
  // leave less than 350px for chat at 1280 once the measured stage shrinks.
  await page.setViewportSize({ width: 1280, height: 900 })
  await expect.poll(async () => (await pane(page).boundingBox())?.width ?? 0).toBeLessThan(700)
  expect((await chat(page).boundingBox())!.width).toBeGreaterThanOrEqual(350)
  expect(await page.getByRole('separator', { name: 'Resize Work Dock' }).getAttribute('data-dragging')).toBeNull()
  await page.mouse.up()
  await expect(pane(page)).toBeVisible()

  await page.setViewportSize({ width: 1440, height: 900 })
  await expect.poll(async () => (await pane(page).boundingBox())?.width ?? 0).toBeCloseTo(736, 0)
})

test('selecting a thread keeps the workspace visible while its room opens', async ({ page }) => {
  await installProjectPagesFixture(page, { chat: true })
  const orgProjectApi = `/api/o/${organization}/projects/project_a`
  const nextSession = 'room_second'
  const nextChat = 'chat_second'
  const nextUrl = `${projectRoute}/session/${nextSession}/chat/${nextChat}`
  const firstRoom = { id: 'room_fixture', title: 'Fixture room', project_id: 'project_a', url: roomRoute }
  const secondRoom = {
    id: nextSession, title: 'Second fixture room', project_id: 'project_a', url: nextUrl,
    git_provider: 'local', selected_repository: 'C:/fixture', status: 'active',
  }
  await page.route(`**${orgProjectApi}/conversations/recent**`, route =>
    route.fulfill({ json: { items: [firstRoom, secondRoom], next_page_id: null } }))
  await page.route(`**${orgProjectApi}/conversations/${nextSession}`, route => route.fulfill({ json: secondRoom }))
  await page.route(`**${orgProjectApi}/sessions/${nextSession}/chats`, route => route.fulfill({
    json: {
      items: [{ chat_hash: nextChat, session_hash: nextSession, title: 'Main', is_main: true, is_open: true, position: 0 }],
      open_chat_hashes: [nextChat],
    },
  }))
  const documents: string[] = []
  const navigations: string[] = []
  const contextWrites: unknown[] = []
  page.on('request', request => {
    const path = new URL(request.url()).pathname
    if (request.resourceType() === 'document') documents.push(path)
    if (path === '/api/user/active-context' && request.method() === 'PATCH') contextWrites.push(request.postDataJSON())
  })
  page.on('framenavigated', frame => {
    if (frame !== page.mainFrame()) return
    const path = new URL(frame.url()).pathname
    if (navigations.at(-1) !== path) navigations.push(path)
  })
  const header = page.locator('[data-pdo-content-header]')
  await page.goto(projectRoute + '/recent')
  const selectWhileLoading = async (label: string, sessionHash: string, priorPath: string) => {
    let resolveAdmission!: () => void
    const responseGate = new Promise<void>(resolve => { resolveAdmission = resolve })
    let received = false
    await page.route('**/api/user/active-context', async route => {
      if (route.request().method() !== 'PATCH' || route.request().postDataJSON().session_hash !== sessionHash) return route.fallback()
      received = true
      await responseGate
      if (sessionHash !== nextSession) return route.fallback()
      return route.fulfill({ json: {
        user: { id: 'viewer_a', email: 'viewer_a@example.test', display_name: 'viewer_a' },
        organization: { public_id: organization, name: 'Fixture organization', tier: 'local' },
        project: { project_id: 'project_a', name: 'Alpha project' },
        chat_session: { session_hash: nextSession, chat_hash: nextChat, project_id: 'project_a' },
        default_route: nextUrl,
      } })
    })
    await threadList(page).getByRole('link', { name: label, exact: true }).click()
    try {
      await expect.poll(() => received).toBe(true)
      await expect(header).toBeVisible({ timeout: 2000 })
      await expect(threadList(page)).toBeVisible()
      await expect(threadList(page).getByRole('status', { name: 'Opening thread' })).toBeVisible()
      await expect(page).toHaveURL(priorPath)
    } finally {
      resolveAdmission()
    }
  }

  await selectWhileLoading('Fixture room', 'room_fixture', projectRoute + '/recent')
  await expect(page).toHaveURL(roomRoute)
  await expect(chat(page)).toBeVisible()
  const oldHeader = await header.elementHandle()
  const search = threadList(page).getByRole('textbox', { name: 'Search thread titles' })
  await search.fill('Second fixture')

  await selectWhileLoading('Second fixture room', nextSession, roomRoute)
  await expect(page).toHaveURL(nextUrl)
  await expect(chat(page).locator(`[data-chat-hash="${nextChat}"]`).last()).toBeVisible()
  await expect(chat(page).locator('textarea')).toBeEditable()
  await expect(search).toHaveValue('Second fixture')
  expect(await oldHeader?.evaluate(node => node.isConnected)).toBe(true)
  expect(documents).toEqual([projectRoute + '/recent'])
  expect(navigations).toEqual([projectRoute + '/recent', roomRoute, nextUrl])
  expect(contextWrites).toEqual([
    { organization_public_id: organization, project_public_id: 'project_a', session_hash: 'room_fixture', chat_hash: 'chat_fixture' },
    { organization_public_id: organization, project_public_id: 'project_a', session_hash: nextSession, chat_hash: nextChat },
  ])
})
