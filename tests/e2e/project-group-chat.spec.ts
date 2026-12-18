import { expect, test, type Page } from '@playwright/test'
import { installProjectPagesFixture, libraryRoute, organization, roomRoute } from './support/project-pages-fixture'

test.skip(!process.env.PDO_PROJECT_PAGES_RUN_DIR, 'Run with the PDO project-pages fixture.')

type GroupParticipant = {
  key: string
  kind: 'person' | 'agent'
  label: string
  role?: 'owner' | 'editor' | 'viewer'
  state?: 'available' | 'offline' | 'draft' | 'ambiguous'
  mention?: string
}

type GroupChatFixtureOptions = {
  selfKey: string
  canPost: boolean
  roster: GroupParticipant[]
  messages: Array<Record<string, unknown>>
}

type GroupChatTestState = {
  __pdoGroupChat?: {
    sent: Array<Record<string, unknown>>
    wsUrls: string[]
    closeRoom?: (code: number) => void
  }
}

const CALL_UNAVAILABLE = 'Calling isn’t available yet.'
const selfKey = 'human-self'
const roster: GroupParticipant[] = [
  { key: selfKey, kind: 'person', label: 'Alex Morgan', role: 'owner' },
  { key: 'human-jordan', kind: 'person', label: 'Jordan Lee', role: 'editor' },
  { key: 'agent-ava', kind: 'agent', label: 'Ava', state: 'available', mention: 'ava' },
  { key: 'agent-max', kind: 'agent', label: 'Max', state: 'offline' },
]
const expectedTeamOrder = ['Alex Morgan', 'Ava', 'Jordan Lee', 'Max']
const roomMessages: Array<Record<string, unknown>> = [
  {
    id: 101,
    uid: '00000000-0000-4000-8000-000000000101',
    channel: 'general',
    type: 'message',
    sender: 'Jordan Lee',
    text: 'I reviewed the launch checklist.',
    time: '09:14',
    author: { kind: 'person', key: 'human-jordan' },
  },
  {
    id: 102,
    uid: '00000000-0000-4000-8000-000000000102',
    channel: 'general',
    type: 'message',
    sender: 'agent-ava',
    text: 'The draft is ready for a final read.',
    time: '09:16',
    author: { kind: 'agent', key: 'agent-ava' },
  },
]

const pane = (page: Page) => page.locator('#dock')
const chat = (page: Page) => page.getByTestId('chat-conversation-column')
const threadList = (page: Page) => page.getByRole('navigation', { name: 'Project threads' })
const team = (page: Page) => page.getByRole('region', { name: 'Project team', exact: true })
const composer = (page: Page) => chat(page).locator('textarea')
const workToggle = (page: Page) =>
  page.getByRole('button', { name: /^(Show|Hide) side panel$/ })
const memberRow = (page: Page, label: string) =>
  team(page).getByRole('button', { name: new RegExp(`^View details for ${label}(?: \\(you\\))?:`) })
const memberPopover = (page: Page, label: string) =>
  page.locator('[data-slot="popover-content"]').filter({ hasText: label }).last()
const threadsDivider = (page: Page) => page.getByRole('separator', { name: 'Resize Threads' })
const dockDivider = (page: Page) => page.getByRole('separator', { name: 'Resize Work Dock' })

function assertNoPageErrors(fixture: { unexpected: string[] }) {
  expect(fixture.unexpected).toEqual([])
}

async function installGroupChatSocket(page: Page, options: GroupChatFixtureOptions) {
  // installProjectPagesFixture installs its base deterministic room socket first.
  // Replacing WebSocket afterwards adds the group-chat scope and participants
  // exchange without editing the shared fixture file.
  await page.addInitScript((fixture) => {
    const sentFrames: Array<Record<string, unknown>> = []
    const wsUrls: string[] = []
    ;(window as unknown as GroupChatTestState).__pdoGroupChat = { sent: sentFrames, wsUrls }
    const clone = <T,>(value: T): T => JSON.parse(JSON.stringify(value)) as T
    const submissionCapability = {
      schema_version: 'pdo.message-submission-capability.v1',
      submission_schema: 'pdo.message-submission.v1',
      receipt_schema: 'pdo.message-receipt.v1',
      submit_supported: true,
      status_supported: true,
      child_supported: false,
      attachments_supported: false,
      scope_kind: 'main',
      delivery_mode: 'governed_main',
      msg_types: ['chat', 'plan'],
      reason: null,
    }

    class GroupChatWebSocket extends EventTarget {
      static readonly CONNECTING = 0
      static readonly OPEN = 1
      static readonly CLOSING = 2
      static readonly CLOSED = 3
      readonly url: string
      readonly protocol = ''
      readonly extensions = ''
      readonly bufferedAmount = 0
      readonly binaryType = 'blob'
      readyState = GroupChatWebSocket.CONNECTING
      onopen: ((event: Event) => void) | null = null
      onmessage: ((event: MessageEvent) => void) | null = null
      onerror: ((event: Event) => void) | null = null
      onclose: ((event: CloseEvent) => void) | null = null
      private origin: Record<string, string>
      private closed = false

      constructor(url: string | URL) {
        super()
        this.url = String(url)
        wsUrls.push(this.url)
        const parsed = new URL(this.url)
        this.origin = {
          organization_public_id: parsed.searchParams.get('organization_public_id') ?? '',
          project_public_id: parsed.searchParams.get('project_public_id') ?? '',
          session_hash: parsed.searchParams.get('session_hash') ?? '',
          chat_hash: parsed.searchParams.get('chat_hash') ?? '',
        }
        const harness = (window as unknown as GroupChatTestState).__pdoGroupChat
        if (harness && this.origin.chat_hash === 'chat_fixture') harness.closeRoom = code => this.close(code)
        queueMicrotask(() => {
          if (this.closed) return
          this.readyState = GroupChatWebSocket.OPEN
          const open = new Event('open')
          this.dispatchEvent(open)
          this.onopen?.(open)
          this.emit({
            type: 'scope_ready',
            data: {
              ...this.origin,
              message_submission: submissionCapability,
              group_chat: { self_key: fixture.selfKey, can_post: fixture.canPost },
              file_inspection: null,
            },
          })
          if (this.origin.project_public_id === 'project_a' && fixture.messages.length > 0) {
            this.emit({ type: 'history_batch', messages: clone(fixture.messages), done: true })
          }
        })
      }

      private emit(payload: unknown) {
        if (this.closed) return
        const message = new MessageEvent('message', { data: JSON.stringify(payload) })
        this.dispatchEvent(message)
        this.onmessage?.(message)
      }

      send(data: string | ArrayBufferLike | Blob | ArrayBufferView) {
        let parsed: Record<string, unknown> | null = null
        try {
          if (typeof data === 'string') parsed = JSON.parse(data) as Record<string, unknown>
        } catch {
          parsed = null
        }
        if (!parsed) return
        sentFrames.push(parsed)
        if (
          parsed.type === 'thread.participants.request'
          && typeof parsed.request_id === 'string'
        ) {
          const requestId = parsed.request_id
          queueMicrotask(() => {
            this.emit({
              type: 'thread.participants',
              request_id: requestId,
              ...this.origin,
              items: this.origin.project_public_id === 'project_b'
                ? [fixture.roster[0], { key: 'beta-only', kind: 'person', label: 'Jamie Park', role: 'editor' }]
                : clone(fixture.roster),
            })
          })
        }
      }

      close(code = 1000, reason = '') {
        if (this.closed) return
        this.closed = true
        this.readyState = GroupChatWebSocket.CLOSED
        const event = new CloseEvent('close', { code, reason, wasClean: true })
        this.dispatchEvent(event)
        this.onclose?.(event)
      }
    }

    Object.defineProperty(window, 'WebSocket', {
      configurable: true,
      value: GroupChatWebSocket,
      writable: true,
    })
  }, options)
}

async function installGroupFixture(page: Page, options: {
  theme?: 'day' | 'night'
  canPost?: boolean
  secondProjectRoom?: boolean
  roster?: GroupParticipant[]
  messages?: Array<Record<string, unknown>>
} = {}) {
  const fixture = await installProjectPagesFixture(page, {
    chat: true,
    secondProjectRoom: options.secondProjectRoom,
    role: options.canPost === false ? 'viewer' : 'owner',
    theme: options.theme ?? 'night',
    browserScheme: 'dark',
  })
  await page.route('**/api/local-runtime/room-invocation-options**', route => route.fulfill({
    json: { actors: [], runtime_sessions: [], repository: { continuity_status: 'attached', id: 'repo_fixture', name: 'Fixture' } },
  }))
  const fixtureRoster = options.roster ?? roster
  await installGroupChatSocket(page, {
    selfKey,
    canPost: options.canPost ?? true,
    roster: options.canPost === false
      ? fixtureRoster.map(m => m.key === selfKey ? { ...m, role: 'viewer' } : m) : fixtureRoster,
    messages: options.messages ?? roomMessages,
  })
  return fixture
}

async function dragSeparator(page: Page, locator: ReturnType<Page['locator']>, targetX: number) {
  const box = await locator.boundingBox()
  expect(box).toBeTruthy()
  const startX = box!.x + box!.width / 2
  const y = box!.y + Math.min(box!.height / 2, 240)
  await page.mouse.move(startX, y)
  await page.mouse.down()
  await page.mouse.move(targetX, y, { steps: 10 })
  await page.mouse.up()
}

async function expectNoHorizontalOverflow(page: Page) {
  const [scrollWidth, viewportWidth] = await page.evaluate(() => [
    document.documentElement.scrollWidth,
    window.innerWidth,
  ])
  expect(scrollWidth).toBeLessThanOrEqual(viewportWidth)
}

test('project navigation opens the shared thread and keeps its draft and Work in the right project', async ({ page }) => {
  const fixture = await installGroupFixture(page, { secondProjectRoom: true })
  const threadsLink = page.getByRole('navigation', { name: 'Project navigation' }).getByRole('link', { name: 'Threads', exact: true })
  const draft = 'Only for Alpha, keep this draft here.'
  await page.goto(libraryRoute())
  await threadsLink.click()
  await expect(page).toHaveURL(`/o/${organization}/p/project_a/recent`)
  await threadList(page).getByRole('link', { name: /^Fixture room/ }).click()
  await expect(page).toHaveURL(roomRoute)
  await expect(memberRow(page, 'Jordan Lee')).toBeVisible()
  await expect(pane(page)).toHaveCount(0)
  await composer(page).fill(draft)
  await workToggle(page).click()
  await expect(pane(page).getByText('project_a-notes.txt', { exact: true })).toBeVisible()
  await expect(page.getByTestId('chat-history-panel')).toHaveCSS('width', '259px')
  await expect(chat(page)).toHaveCSS('width', '351px')
  await expect(pane(page)).toHaveCSS('width', '736px')
  await threadsDivider(page).press('Home')
  await expect(threadsDivider(page)).toHaveAttribute('aria-valuenow', '226')
  await chat(page).getByRole('button', { name: 'Reply to Ava' }).click()
  await expect(chat(page).getByRole('group', { name: 'Reply target' })).toContainText('Ava')

  await page.getByRole('button', { name: 'Project menu, Alpha project' }).click()
  await page.getByRole('menuitem', { name: 'Beta project' }).click()
  await expect(page).toHaveURL(libraryRoute('project_b'))
  await expect(threadsLink).toHaveAttribute('href', `/o/${organization}/p/project_b/recent`)
  await expect(team(page)).toHaveCount(0)
  await expect(chat(page)).toHaveCount(0)
  await expect(pane(page)).toHaveCount(0)
  await expect(page.getByText('project_a-notes.txt', { exact: true })).toHaveCount(0)
  await threadsLink.click()
  await threadList(page).getByRole('link', { name: /^Beta room/ }).click()
  await expect(memberRow(page, 'Jamie Park')).toBeVisible()
  await expect(memberRow(page, 'Jordan Lee')).toHaveCount(0)
  await expect(chat(page).locator('[data-message-sequence]')).toHaveCount(0)
  await expect(chat(page).getByRole('group', { name: 'Reply target' })).toHaveCount(0)
  await expect(composer(page)).toHaveValue('')
  await expect(pane(page)).toHaveCount(0)
  await workToggle(page).click()
  await expect(pane(page).getByText('project_b-notes.txt', { exact: true })).toBeVisible()
  await expect(pane(page)).not.toContainText('project_a-notes.txt')
  await expect(threadsDivider(page)).toHaveAttribute('aria-valuenow', '259')
  await composer(page).fill('Beta draft')

  await page.getByRole('button', { name: 'Project menu, Beta project' }).click()
  await page.getByRole('menuitem', { name: 'Alpha project' }).click()
  await expect(page).toHaveURL(libraryRoute())
  await expect(page.getByRole('button', { name: 'Project menu, Alpha project' })).toBeVisible()
  await expect(threadsLink).toHaveAttribute('href', roomRoute + '?threads=1')
  await threadsLink.click()
  await expect(page).toHaveURL(roomRoute + '?threads=1')
  await expect(memberRow(page, 'Jordan Lee')).toBeVisible()
  await expect(memberRow(page, 'Jamie Park')).toHaveCount(0)
  await expect(composer(page)).toHaveValue(draft)
  await expect(chat(page).getByRole('group', { name: 'Reply target' })).toContainText('Ava')
  await expect(threadsDivider(page)).toHaveAttribute('aria-valuenow', '226')
  await expect(pane(page).getByText('project_a-notes.txt', { exact: true })).toBeVisible()
  assertNoPageErrors(fixture)
})

test('Team, participant actions, and mixed authored rows work in the project thread', async ({ page }, testInfo) => {
  const fixture = await installGroupFixture(page)
  const draft = 'Keep this launch draft while I open the team.'
  await page.goto(roomRoute)

  await expect(team(page)).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Threads', exact: true })).toBeVisible()
  for (const label of expectedTeamOrder) {
    await expect(memberRow(page, label)).toBeVisible()
  }
  await expect(team(page).getByText('Agent · Available', { exact: true })).toBeVisible()
  await expect(team(page).getByText('Agent · Offline', { exact: true })).toBeVisible()

  // The Team list is one mixed, name-sorted list rather than split people/agent lists.
  const renderedOrder = await team(page)
    .locator('li button[aria-label^="View details for"]')
    .evaluateAll((nodes) => nodes
      .map(node => ({ label: node.getAttribute('aria-label') ?? '', y: node.getBoundingClientRect().y }))
      .sort((left, right) => left.y - right.y)
      .map(item => item.label))
  const orderLabels = renderedOrder.map((ariaLabel) => expectedTeamOrder.find(label => ariaLabel.includes(`for ${label}`)) ?? ariaLabel)
  expect(orderLabels).toEqual(expectedTeamOrder)

  // The browser requests the scoped roster with only its four public socket fields.
  const sentFrames = await page.evaluate(() => (window as unknown as GroupChatTestState).__pdoGroupChat?.sent ?? [])
  const participantRequests = sentFrames.filter(frame => frame.type === 'thread.participants.request')
  expect(participantRequests.length).toBeGreaterThan(0)
  expect(participantRequests[0]).toMatchObject({
    type: 'thread.participants.request',
    organization_public_id: organization,
    project_public_id: 'project_a',
    session_hash: 'room_fixture',
    chat_hash: 'chat_fixture',
  })
  expect(typeof participantRequests[0].request_id).toBe('string')
  for (const forbidden of ['author', 'sender', 'role', 'self_key', 'can_post', 'authorization', 'token']) {
    expect(participantRequests[0]).not.toHaveProperty(forbidden)
  }

  await expect(chat(page).locator('[data-message-sender="Jordan Lee"]')).toContainText('Jordan Lee')
  await expect(chat(page).locator('[data-message-sender="Jordan Lee"]')).toContainText('Editor')
  await expect(chat(page).locator('[data-message-sender="Jordan Lee"]')).toContainText('I reviewed the launch checklist.')
  await expect(chat(page).locator('[data-message-sequence="102"]')).toContainText('Ava')
  await expect(chat(page).locator('[data-message-sequence="102"]')).toContainText('Agent · Available')
  await expect(chat(page).locator('[data-message-sequence="102"]')).toContainText('The draft is ready for a final read.')
  await expect(chat(page).locator('[data-slot="group-byline"][data-kind="person"]')).toHaveCount(1)
  await expect(chat(page).locator('[data-slot="group-byline"][data-kind="agent"]')).toHaveCount(1)
  const chatAvatar = chat(page).locator('[data-message-sequence="102"] .pdo-group-avatar')
  await expect(chatAvatar).toHaveCSS('background-color', await memberRow(page, 'Ava')
    .locator('.pdo-team-avatar-fallback').evaluate(el => getComputedStyle(el).backgroundColor))
  await page.screenshot({ path: testInfo.outputPath('project-group-chat-night.png') })

  await composer(page).fill(draft)
  await memberRow(page, 'Jordan Lee').click()
  const humanPopover = memberPopover(page, 'Jordan Lee')
  await expect(humanPopover).toBeVisible()
  await expect(humanPopover.getByRole('button', { name: 'Text', exact: true })).toBeEnabled()
  await humanPopover.getByRole('button', { name: 'Text', exact: true }).click()
  await expect.poll(async () => composer(page).inputValue()).toContain(draft)

  await memberRow(page, 'Max').click()
  const offlinePopover = memberPopover(page, 'Max')
  await expect(offlinePopover).toBeVisible()
  await expect(offlinePopover.getByText('Agent · Offline', { exact: true })).toBeVisible()
  await expect(offlinePopover.getByRole('button', { name: 'Text', exact: true })).toBeDisabled()
  await offlinePopover.getByRole('button', { name: 'Call', exact: true }).click()
  await expect(page.getByText(CALL_UNAVAILABLE, { exact: true }).first()).toBeVisible()

  // The dedicated composer controls are visible, add only connected mentions,
  // and preserve the existing draft.
  const controls = page.getByTestId('group-chat-controls')
  await expect(controls).toBeVisible()
  await expect(controls.getByRole('button', { name: 'Text', exact: true })).toBeVisible()
  await expect(controls.getByRole('button', { name: 'Call', exact: true })).toBeVisible()
  await controls.getByTestId('group-chat-call').click()
  await expect(page.getByText(CALL_UNAVAILABLE, { exact: true }).first()).toBeVisible()
  await controls.getByTestId('group-chat-to').click()
  await expect(page.getByTestId('group-mention-agent-ava')).toBeVisible()
  await expect(page.getByTestId('group-mention-agent-max')).toBeDisabled()
  await expect(page.getByTestId('group-mention-all')).toBeEnabled()
  await page.getByTestId('group-mention-all').click()
  await expect.poll(async () => composer(page).inputValue()).toContain(draft)
  await expect.poll(async () => composer(page).inputValue()).toContain('@ava')

  assertNoPageErrors(fixture)
})

test('a temporary outage restores the roster and history while revocation clears the screen', async ({ page }) => {
  const fixture = await installGroupFixture(page)
  await page.goto(roomRoute)
  await expect(memberRow(page, 'Ava')).toBeVisible()
  await composer(page).fill('Keep the unsent draft')
  for (let attempt = 0; attempt < 3; attempt++) {
    await page.evaluate(() => (window as unknown as GroupChatTestState).__pdoGroupChat!.closeRoom!(1013))
    await expect(team(page)).toHaveCount(0)
    await expect(memberRow(page, 'Ava')).toBeVisible()
    await expect(composer(page)).toHaveValue('Keep the unsent draft')
    await expect(chat(page).locator('[data-message-sequence]')).toHaveCount(2)
  }
  await page.evaluate(() => (window as unknown as GroupChatTestState).__pdoGroupChat!.closeRoom!(4004))
  await expect(team(page)).toHaveCount(0)
  await expect(chat(page).locator('[data-message-sequence]')).toHaveCount(0)
  assertNoPageErrors(fixture)
})

test('viewers can read the team and history without a write action', async ({ page }) => {
  const fixture = await installGroupFixture(page, { canPost: false })
  await page.goto(roomRoute)
  await expect(memberRow(page, 'Jordan Lee')).toBeVisible()
  await expect(chat(page).getByText('The draft is ready for a final read.')).toBeVisible()
  await expect(composer(page)).not.toBeEditable()
  await expect(chat(page).getByRole('button', { name: 'Send message' })).toBeDisabled()
  await expect(chat(page).getByTestId('group-chat-to')).toBeDisabled()
  await expect(chat(page).getByRole('button', { name: 'Reply to Ava' })).toHaveCount(0)
  assertNoPageErrors(fixture)
})

test('Work Dock toggles and both desktop dividers clamp with usable chat width', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const fixture = await installGroupFixture(page, { theme: 'day' })
  const draft = 'Draft survives opening and closing the Work Dock.'
  await page.goto(roomRoute)
  await composer(page).fill(draft)

  const toggle = workToggle(page)
  await expect(toggle).toBeVisible()
  await expect(pane(page)).toHaveCount(0)
  await toggle.click()
  await expect(pane(page)).toBeVisible()
  await expect(toggle).toHaveAccessibleName('Hide side panel')
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')

  const stage = page.getByTestId('workspace-view')
  const stageBox = await stage.boundingBox()
  const dockBox = await pane(page).boundingBox()
  const chatBox = await chat(page).boundingBox()
  const threadsBox = await threadList(page).boundingBox()
  expect(stageBox && dockBox && chatBox && threadsBox).toBeTruthy()
  expect(dockBox!.width).toBeCloseTo(736, 0)
  expect(chatBox!.width).toBeGreaterThanOrEqual(350)
  expect(threadsBox!.width).toBeGreaterThanOrEqual(225)
  expect(threadsBox!.width).toBeLessThanOrEqual(441)
  await expectNoHorizontalOverflow(page)
  await page.screenshot({ path: testInfo.outputPath('project-group-chat-work-dock-day.png') })
  await memberRow(page, 'Jordan Lee').click()
  const contact = memberPopover(page, 'Jordan Lee')
  await contact.getByRole('button', { name: 'Text', exact: true }).click()
  await expect(contact).toBeHidden()
  await expect(pane(page)).toBeVisible()
  await expect(composer(page)).toBeFocused()
  await expect(composer(page)).toHaveValue('Jordan Lee, ' + draft)

  const threadsHandle = threadsDivider(page)
  const dockHandle = dockDivider(page)
  await expect(threadsHandle).toBeVisible()
  await expect(dockHandle).toBeVisible()
  await expect(threadsHandle).toHaveAttribute('aria-orientation', 'vertical')
  await expect(dockHandle).toHaveAttribute('aria-orientation', 'vertical')

  const threadMin = Number(await threadsHandle.getAttribute('aria-valuemin'))
  const threadMax = Number(await threadsHandle.getAttribute('aria-valuemax'))
  expect(threadMin).toBeGreaterThanOrEqual(225)
  expect(threadMax).toBeLessThanOrEqual(441)
  expect(threadMax).toBeGreaterThanOrEqual(threadMin)

  await threadsHandle.focus()
  await page.keyboard.press('Home')
  await expect.poll(async () => Number(await threadsHandle.getAttribute('aria-valuenow'))).toBe(Math.round(threadMin))
  const afterThreadHome = await threadList(page).boundingBox()
  expect(afterThreadHome!.width).toBeGreaterThanOrEqual(225)
  expect(afterThreadHome!.width).toBeLessThanOrEqual(441)
  await page.keyboard.press('End')
  await expect.poll(async () => Number(await threadsHandle.getAttribute('aria-valuenow'))).toBe(Math.round(threadMax))
  const afterThreadEnd = await threadList(page).boundingBox()
  expect(afterThreadEnd!.width).toBeLessThanOrEqual(441)
  expect((await chat(page).boundingBox())!.width).toBeGreaterThanOrEqual(350)
  await page.keyboard.press('Home')
  await page.keyboard.press('ArrowRight')
  await expect.poll(async () => Number(await threadsHandle.getAttribute('aria-valuenow'))).toBeGreaterThan(Math.round(threadMin))
  await page.keyboard.press('ArrowLeft')
  await expect.poll(async () => Number(await threadsHandle.getAttribute('aria-valuenow'))).toBe(Math.round(threadMin))
  await dragSeparator(page, threadsHandle, 1400)
  await expect.poll(async () => Number(await threadsHandle.getAttribute('aria-valuenow'))).toBe(Math.round(threadMax))
  const afterThreadDragMax = await threadList(page).boundingBox()
  expect(afterThreadDragMax!.width).toBeLessThanOrEqual(441)
  expect((await chat(page).boundingBox())!.width).toBeGreaterThanOrEqual(350)
  await dragSeparator(page, threadsHandle, 2)
  await expect.poll(async () => Number(await threadsHandle.getAttribute('aria-valuenow'))).toBe(Math.round(threadMin))
  expect((await threadList(page).boundingBox())!.width).toBeGreaterThanOrEqual(225)
  await expectNoHorizontalOverflow(page)

  const dockMin = Number(await dockHandle.getAttribute('aria-valuemin'))
  const dockMax = Number(await dockHandle.getAttribute('aria-valuemax'))
  expect(dockMax).toBeGreaterThanOrEqual(dockMin)
  await dockHandle.focus()
  await page.keyboard.press('End')
  await expect.poll(async () => Number(await dockHandle.getAttribute('aria-valuenow'))).toBe(Math.round(dockMax))
  const dockAtMax = await pane(page).boundingBox()
  expect(dockAtMax!.width).toBeCloseTo(stageBox!.width * dockMax / 100, 0)
  expect((await chat(page).boundingBox())!.width).toBeGreaterThanOrEqual(350)
  await page.keyboard.press('Home')
  await expect.poll(async () => Number(await dockHandle.getAttribute('aria-valuenow'))).toBe(Math.round(dockMin))
  const dockAtMin = await pane(page).boundingBox()
  expect(dockAtMin!.width).toBeCloseTo(360, 0)
  expect((await chat(page).boundingBox())!.width).toBeGreaterThanOrEqual(350)
  await dragSeparator(page, dockHandle, 2)
  await expect.poll(async () => Number(await dockHandle.getAttribute('aria-valuenow'))).toBe(Math.round(dockMax))
  expect((await chat(page).boundingBox())!.width).toBeGreaterThanOrEqual(350)
  const activityTab = pane(page).getByRole('tab', { name: 'Activity', exact: true })
  await activityTab.click()
  await expect(activityTab).toHaveAttribute('aria-selected', 'true')

  const stageRight = stageBox!.x + stageBox!.width
  const holdDockAtWidth = async (width: number) => {
    const box = await dockHandle.boundingBox()
    expect(box).toBeTruthy()
    const y = box!.y + Math.min(box!.height / 2, 240)
    await page.mouse.move(box!.x + box!.width / 2, y)
    await page.mouse.down()
    await page.mouse.move(stageRight - width - box!.width / 2, y, { steps: 10 })
  }
  const readDockWidth = async () => (await pane(page).boundingBox())?.width ?? 0

  // Release between the 272 px hide threshold and the 360 px resting minimum.
  await holdDockAtWidth(320)
  await expect(pane(page)).toBeVisible()
  await expect.poll(readDockWidth).toBeLessThan(350)
  expect(await readDockWidth()).toBeGreaterThan(272)
  await expect(page.getByText('Drag farther to hide', { exact: true }).first()).toBeVisible()
  await page.mouse.up()
  await expect.poll(readDockWidth).toBeCloseTo(360, 0)
  await expect(activityTab).toHaveAttribute('aria-selected', 'true')

  // Save a width distinguishable from both the minimum and the initial 736 px.
  await holdDockAtWidth(500)
  await page.mouse.up()
  await expect(dockHandle).not.toHaveAttribute('data-dragging', 'true')
  await expect.poll(readDockWidth).toBeGreaterThan(480)
  await expect.poll(readDockWidth).toBeLessThan(520)
  const savedWidth = await readDockWidth()

  // Reaching the far edge arms dismissal. The panel remains until release.
  await holdDockAtWidth(5)
  await expect(pane(page)).toBeVisible()
  await expect.poll(readDockWidth).toBeLessThan(272)
  await expect(page.getByText('Release to hide', { exact: true }).first()).toBeVisible()
  await page.mouse.up()
  await expect(pane(page)).toHaveCount(0)
  await expect(toggle).toHaveAccessibleName('Show side panel')
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(toggle).toBeFocused()

  await toggle.click()
  await expect(pane(page)).toBeVisible()
  await expect.poll(readDockWidth).toBeCloseTo(savedWidth, 0)
  await expect(activityTab).toHaveAttribute('aria-selected', 'true')
  expect((await chat(page).boundingBox())!.width).toBeGreaterThanOrEqual(350)
  await expectNoHorizontalOverflow(page)

  await toggle.click()
  await expect(pane(page)).toHaveCount(0)
  await expect(toggle).toHaveAccessibleName('Show side panel')
  await toggle.click()
  await expect(pane(page)).toBeVisible()
  await expect.poll(async () => composer(page).inputValue()).toContain(draft)

  assertNoPageErrors(fixture)
})

test('Phone access exposes the Team drawer, composer controls, and Work Dock without losing the draft', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const fixture = await installGroupFixture(page)
  const draft = 'Draft on phone stays put.'
  await page.goto(roomRoute)
  await expect(composer(page)).toBeVisible()
  await composer(page).fill(draft)
  await expectNoHorizontalOverflow(page)

  await chat(page).getByRole('button', { name: 'Show project threads' }).click()
  const threadsDrawer = page.getByRole('dialog', { name: 'Threads', exact: true })
  await expect(threadsDrawer).toBeVisible()
  await expect(team(page)).toBeVisible()
  for (const label of expectedTeamOrder) {
    await expect(memberRow(page, label)).toBeVisible()
  }
  await page.screenshot({ path: testInfo.outputPath('project-group-chat-phone-team.png') })

  await memberRow(page, 'Jordan Lee').click()
  const popover = memberPopover(page, 'Jordan Lee')
  await expect(popover).toBeVisible()
  const textButton = popover.getByRole('button', { name: 'Text', exact: true })
  await expect(textButton).toBeEnabled()
  await textButton.click()
  await expect.poll(async () => composer(page).inputValue()).toContain(draft)
  await expect(threadsDrawer).toHaveCount(0)
  await expect(composer(page)).toBeFocused()
  await expect(composer(page)).toHaveValue(new RegExp(draft.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
  await expectNoHorizontalOverflow(page)

  const toggle = workToggle(page)
  await expect(toggle).toBeVisible()
  await toggle.click()
  await expect(page.getByRole('dialog', { name: 'Work Dock', exact: true })).toBeVisible()
  await expect(threadsDivider(page)).toHaveCount(0)
  await expect(dockDivider(page)).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog', { name: 'Work Dock', exact: true })).toHaveCount(0)
  await expect(toggle).toBeFocused()
  await expect.poll(async () => composer(page).inputValue()).toContain(draft)

  const controls = page.getByTestId('group-chat-controls')
  await expect(controls).toBeVisible()
  await expect(controls.getByRole('button', { name: 'Text', exact: true })).toBeVisible()
  await expect(controls.getByRole('button', { name: 'Call', exact: true })).toBeVisible()
  await controls.getByTestId('group-chat-call').click()
  await expect(page.getByText(CALL_UNAVAILABLE, { exact: true }).first()).toBeVisible()
  await expectNoHorizontalOverflow(page)
  await page.screenshot({ path: testInfo.outputPath('project-group-chat-phone-controls.png') })

  assertNoPageErrors(fixture)
})

const replyContextExcerpt =
  'Compare the signup flow with the brief, confirm the launch checklist with Alex, review the confirmation wording with Jordan, and check the release notes before publishing the updated launch brief for the whole team.'

const replyContextRoster: GroupParticipant[] = [
  ...roster,
  { key: 'agent-long-1', kind: 'agent', label: 'Alexandria Montgomery', state: 'available', mention: 'alexandria' },
  { key: 'agent-long-2', kind: 'agent', label: 'Bartholomew Featherstonehaugh', state: 'offline' },
]

// Focused reply-context rows are local to these cases; other tests keep the original two-row fixture.
function replyContextMessages(): Array<Record<string, unknown>> {
  return [
    {
      id: 201,
      uid: '00000000-0000-4000-8000-000000000201',
      channel: 'general',
      type: 'message',
      sender: 'Alex Morgan',
      text: replyContextExcerpt,
      time: '10:00',
      author: { kind: 'person', key: selfKey },
      queued_agent_ids: ['agent-ava', 'agent-max', 'agent-long-1', 'agent-long-2'],
    },
    {
      id: 202,
      uid: '00000000-0000-4000-8000-000000000202',
      channel: 'general',
      type: 'message',
      sender: 'Jordan Lee',
      text: 'I checked the signup page. The confirmation wording still needs a review.',
      time: '10:01',
      author: { kind: 'person', key: 'human-jordan' },
      reply_to: 201,
    },
    {
      id: 203,
      uid: '00000000-0000-4000-8000-000000000203',
      channel: 'general',
      type: 'message',
      sender: 'agent-ava',
      text: '',
      time: '10:02',
      author: { kind: 'agent', key: 'agent-ava' },
      attachments: [
        {
          name: 'empty-note.txt',
          url: 'https://pdo-fixture.invalid/download/empty-parent',
          mediaType: 'text/plain',
        },
      ],
    },
    {
      id: 204,
      uid: '00000000-0000-4000-8000-000000000204',
      channel: 'general',
      type: 'message',
      sender: 'Jordan Lee',
      text: 'Acknowledged the empty note.',
      time: '10:03',
      author: { kind: 'person', key: 'human-jordan' },
      reply_to: 203,
    },
    {
      id: 205,
      uid: '00000000-0000-4000-8000-000000000205',
      channel: 'general',
      type: 'message',
      sender: 'Jordan Lee',
      text: 'This reply points at a parent that is not in history.',
      time: '10:04',
      author: { kind: 'person', key: 'human-jordan' },
      reply_to: 9999,
    },
  ]
}

async function replyContextMetrics(locator: ReturnType<Page['locator']>) {
  return locator.evaluate((root) => {
    const parseColor = (value: string) => {
      const match = value.match(/rgba?\(([^)]+)\)/)
      if (!match) return [0, 0, 0, 1]
      const parts = match[1].split(',').map(part => Number(part.trim()))
      return [parts[0] ?? 0, parts[1] ?? 0, parts[2] ?? 0, parts[3] ?? 1]
    }
    const effectiveBackground = (node: Element) => {
      const layers: Array<[number, number, number, number]> = []
      let current: Element | null = node
      while (current) {
        const [r, g, b, a] = parseColor(getComputedStyle(current).backgroundColor)
        layers.push([r, g, b, a])
        current = current.parentElement
      }
      let color = [255, 255, 255]
      for (const [r, g, b, a] of layers.reverse()) {
        color = [r * a + color[0] * (1 - a), g * a + color[1] * (1 - a), b * a + color[2] * (1 - a)]
      }
      return color
    }
    const luminance = (color: number[]) => {
      const [r, g, b] = color.map((channel) => {
        const value = channel / 255
        return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
      })
      return 0.2126 * (r ?? 0) + 0.7152 * (g ?? 0) + 0.0722 * (b ?? 0)
    }
    const contrast = (foreground: number[], background: number[]) => {
      const first = luminance(foreground)
      const second = luminance(background)
      return (Math.max(first, second) + 0.05) / (Math.min(first, second) + 0.05)
    }
    const label = root.querySelector('.pdo-thread-reply-context-label')
    const excerpt = root.querySelector('.pdo-thread-reply-context-excerpt') as HTMLElement | null
    if (!label || !excerpt) return null
    const background = effectiveBackground(root)
    return {
      labelContrast: contrast(parseColor(getComputedStyle(label).color).slice(0, 3), background),
      excerptContrast: contrast(parseColor(getComputedStyle(excerpt).color).slice(0, 3), background),
      excerptLineClamp: getComputedStyle(excerpt).getPropertyValue('-webkit-line-clamp'),
      excerptHeight: excerpt.getBoundingClientRect().height,
      excerptLineHeight: Number.parseFloat(getComputedStyle(excerpt).lineHeight),
      excerptClipped: excerpt.scrollHeight > excerpt.clientHeight,
    }
  })
}

for (const theme of ['day', 'night'] as const) {
  test(`project Threads reply context and queue receipt render in ${theme} at the desktop Work Dock split`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 1440, height: 900 })
    const fixture = await installGroupFixture(page, {
      theme,
      roster: replyContextRoster,
      messages: replyContextMessages(),
    })
    await page.goto(roomRoute)
    await workToggle(page).click()
    await expect(pane(page)).toBeVisible()
    await expect(chat(page)).toHaveCSS('width', '351px')
    await expect(pane(page)).toHaveCSS('width', '736px')
    await expect(chat(page).locator('[data-message-sequence]')).toHaveCount(5)
    await expectNoHorizontalOverflow(page)

    const replyRow = chat(page).locator('[data-message-sequence="202"]')
    const inset = replyRow.locator('[data-slot="thread-reply-context"]')
    await expect(inset).toBeVisible()
    const label = inset.locator('.pdo-thread-reply-context-label')
    const excerpt = inset.locator('.pdo-thread-reply-context-excerpt')
    await expect(label).toHaveText('Reply to Alex Morgan')
    await expect(excerpt).toHaveText(replyContextExcerpt)
    await expect(inset).toHaveCSS('background-color', theme === 'day' ? 'rgb(235, 235, 235)' : 'rgba(255, 255, 255, 0.07)')
    await expect(inset).toHaveCSS('border-left-color', theme === 'day' ? 'rgb(19, 91, 69)' : 'rgb(217, 255, 122)')
    await expect(inset).toHaveCSS('border-left-width', '2px')
    await expect(label).toHaveCSS('color', theme === 'day' ? 'rgb(21, 21, 21)' : 'rgb(235, 235, 235)')
    await expect(excerpt).toHaveCSS('color', theme === 'day' ? 'rgb(69, 69, 69)' : 'rgb(197, 197, 197)')
    const metrics = await replyContextMetrics(inset)
    expect(metrics).toBeTruthy()
    expect(metrics!.labelContrast).toBeGreaterThanOrEqual(4.5)
    expect(metrics!.excerptContrast).toBeGreaterThanOrEqual(4.5)
    expect(metrics!.excerptLineClamp).toBe('2')
    expect(metrics!.excerptClipped).toBe(true)
    expect(metrics!.excerptHeight).toBeGreaterThanOrEqual(metrics!.excerptLineHeight * 2 - 1)
    expect(metrics!.excerptHeight).toBeLessThanOrEqual(metrics!.excerptLineHeight * 2 + 1)

    const emptyParentInset = chat(page).locator('[data-message-sequence="204"] [data-slot="thread-reply-context"]')
    await expect(emptyParentInset).toBeVisible()
    await expect(emptyParentInset.locator('.pdo-thread-reply-context-label')).toHaveText('Reply to Ava')
    await expect(emptyParentInset.locator('.pdo-thread-reply-context-excerpt')).toHaveCount(0)

    const missingParentRow = chat(page).locator('[data-message-sequence="205"]')
    await expect(missingParentRow).toContainText('This reply points at a parent that is not in history.')
    await expect(missingParentRow.locator('[data-slot="thread-reply-context"]')).toHaveCount(0)
    await expect(missingParentRow).not.toContainText('Reply to')

    const ownerRow = chat(page).locator('[data-message-sequence="201"]')
    const delivery = ownerRow.locator('[data-slot="group-delivery"]')
    await expect(delivery).toBeVisible()
    await expect(delivery.locator('.pdo-group-delivery-label')).toHaveText('Queued for')
    await expect(delivery.locator('.pdo-group-delivery-names')).toHaveText(
      'Ava, Max, Alexandria Montgomery, Bartholomew Featherstonehaugh',
    )
    const placement = await ownerRow.evaluate((row) => {
      const paragraph = row.querySelector('p')
      const receipt = row.querySelector('[data-slot="group-delivery"]')
      const content = row.querySelector('.pdo-thread-message-content')
      if (!paragraph || !receipt || !content) return null
      const paragraphBox = paragraph.getBoundingClientRect()
      const receiptBox = receipt.getBoundingClientRect()
      const contentBox = content.getBoundingClientRect()
      return {
        paragraphBottom: paragraphBox.bottom,
        receiptTop: receiptBox.top,
        receiptBottom: receiptBox.bottom,
        receiptRight: receiptBox.right,
        receiptHeight: receiptBox.height,
        receiptLineHeight: Number.parseFloat(getComputedStyle(receipt).lineHeight),
        contentRight: contentBox.right,
        contentBottom: contentBox.bottom,
      }
    })
    expect(placement).toBeTruthy()
    expect(placement!.receiptTop).toBeGreaterThanOrEqual(placement!.paragraphBottom - 1)
    expect(placement!.receiptHeight).toBeGreaterThan(placement!.receiptLineHeight * 1.5)
    expect(placement!.receiptRight).toBeLessThanOrEqual(placement!.contentRight + 1)
    expect(placement!.receiptBottom).toBeLessThanOrEqual(placement!.contentBottom + 1)

    await replyRow.getByRole('button', { name: 'Reply to Jordan Lee', exact: true }).click()
    await expect(chat(page).getByRole('group', { name: 'Reply target' })).toContainText('Jordan Lee')
    await chat(page).getByRole('button', { name: 'Clear reply target' }).click()
    await expect(chat(page).getByRole('group', { name: 'Reply target' })).toHaveCount(0)

    await page.screenshot({ path: testInfo.outputPath(`project-group-chat-reply-context-${theme}.png`) })
    assertNoPageErrors(fixture)
  })
}
