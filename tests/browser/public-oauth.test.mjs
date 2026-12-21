import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import path from 'node:path'
import { after, before, test } from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { chromium, expect, firefox } from '@playwright/test'

const web = fileURLToPath(new URL('../../apps/web/', import.meta.url))
// Screenshots are opt-in so the public test tree never writes to private paths.
const screenshotDir = process.env.PDO_BROWSER_SCREENSHOT_DIR || ''
const requireWeb = createRequire(path.join(web, 'package.json'))
const { preview } = await import(pathToFileURL(requireWeb.resolve('vite')).href)
let browser
let server
let origin

before(async () => {
  server = await preview({ root: web, logLevel: 'error', preview: { host: '127.0.0.1', port: 0 } })
  origin = 'http://127.0.0.1:' + server.httpServer.address().port
  browser = await (process.env.PDO_BROWSER === 'firefox' ? firefox : chromium).launch()
})

after(async () => {
  await browser?.close()
  await server?.close()
})

const signedOut = () => ({ status: 401, json: { detail: 'missing session credential' } })
// Synthetic provider: stands in for the Auth0 GitHub connection the Dev API
// will enable once tenant credentials exist.
const githubCapability = {
  json: { providers: [{ id: 'github', label: 'GitHub', connection: 'github' }] },
}
const account = {
  user: { id: 'oauth-user', email: 'oauth@example.test', display_name: 'OAuth User' },
  organization: { public_id: 'oauth-org', name: "OAuth User's organization", tier: 'free' },
  default_route: '/o/oauth-org/projects',
}

async function visit(t, handlers = {}) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' })
  t.after(() => context.close())
  const calls = []
  await context.route('**/*', async route => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.origin !== origin) return route.abort()
    if (url.pathname === '/auth/oauth/auth0' && request.isNavigationRequest()) {
      calls.push({ method: request.method(), path: url.pathname, search: url.search })
      return route.fulfill({
        status: 200,
        contentType: 'text/html',
        body: '<!doctype html><title>IdP stub</title><p>Authorization redirect stub</p>',
      })
    }
    if (request.resourceType() === 'document') return route.continue()
    if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/auth/')) {
      calls.push({
        method: request.method(),
        path: url.pathname,
        search: url.search,
        body: request.postData(),
      })
      let result
      if (url.pathname === '/api/user/account') result = handlers.account ? handlers.account() : signedOut()
      else if (url.pathname === '/auth/oauth/providers') {
        result = handlers.providers
          ? handlers.providers()
          : { status: 503, json: { detail: 'oauth provider auth0 is not configured' } }
      } else if (url.pathname === '/auth/oauth/exchange') {
        result = handlers.exchange ? handlers.exchange(request) : { status: 404, json: {} }
      } else if (url.pathname === '/auth/local-owner/setup-status') result = { json: { setup_required: false } }
      else if (url.pathname === '/api/o/oauth-org/projects') result = handlers.projects ? handlers.projects() : { json: { items: [] } }
      else result = { status: 404, json: {} }
      if (result === 'pending') return
      result = await result
      return route.fulfill(result)
    }
    return route.continue()
  })
  const page = await context.newPage()
  return { page, calls }
}

test('GitHub sign-in stays hidden by default while email sign-in remains available', async t => {
  const { page, calls } = await visit(t)
  await page.goto(origin + '/login', { waitUntil: 'domcontentloaded' })
  await expect(page.getByLabel('Email', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible()
  await expect.poll(() => calls.some(call => call.path === '/auth/oauth/providers')).toBe(true)
  await expect(page.getByRole('button', { name: /Continue with GitHub/ })).toHaveCount(0)

  await page.goto(origin + '/signup', { waitUntil: 'domcontentloaded' })
  await expect(page.getByLabel('Email', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Create account' })).toBeVisible()
  await expect(page.getByRole('button', { name: /Continue with GitHub/ })).toHaveCount(0)
})

test('an enabled deployment shows Continue with GitHub on sign-in and sign-up and starts Auth0 with the GitHub connection', async t => {
  const { page, calls } = await visit(t, { providers: () => githubCapability })
  await page.goto(origin + '/login?next=%2Fo%2Foauth-org%2Fprojects', { waitUntil: 'domcontentloaded' })
  const loginButton = page.getByRole('button', { name: 'Continue with GitHub' })
  await expect(loginButton).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible()
  if (screenshotDir) await page.screenshot({ path: path.join(screenshotDir, 'acceptance-entry.png') })
  await loginButton.click()
  await page.waitForURL('**/auth/oauth/auth0**')
  const loginStart = calls.find(call => call.path === '/auth/oauth/auth0')
  assert.ok(loginStart, 'login start request recorded')
  assert.equal(new URLSearchParams(loginStart.search).get('connection'), 'github')
  assert.equal(new URLSearchParams(loginStart.search).get('next'), '/o/oauth-org/projects')
  await expect(page.getByText('Authorization redirect stub')).toBeVisible()

  await page.goto(origin + '/signup?next=%2Fo%2Foauth-org%2Fprojects', { waitUntil: 'domcontentloaded' })
  const signupButton = page.getByRole('button', { name: 'Continue with GitHub' })
  await expect(signupButton).toBeVisible()
  await expect(page.getByRole('button', { name: 'Create account' })).toBeVisible()
  await signupButton.click()
  await page.waitForURL('**/auth/oauth/auth0**')
  const starts = calls.filter(call => call.path === '/auth/oauth/auth0')
  assert.equal(starts.length, 2)
  assert.equal(new URLSearchParams(starts[1].search).get('connection'), 'github')
  assert.equal(new URLSearchParams(starts[1].search).get('next'), '/o/oauth-org/projects')
})

test('provider cancellation and failed completion show an intelligible message and keep email sign-in', async t => {
  const cancelled = await visit(t, { providers: () => githubCapability })
  await cancelled.page.goto(origin + '/login?auth_error=sign-in%20was%20cancelled&next=%2Fhome', {
    waitUntil: 'domcontentloaded',
  })
  await expect
    .poll(() => cancelled.calls.some(call => call.path === '/auth/local-owner/setup-status'))
    .toBe(true)
  await expect(cancelled.page.getByRole('alert')).toContainText('sign-in was cancelled')
  await expect(cancelled.page.getByLabel('Email', { exact: true })).toBeVisible()
  await expect(cancelled.page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible()
  await expect(cancelled.page.getByRole('button', { name: 'Continue with GitHub' })).toBeVisible()

  const expired = await visit(t, {
    providers: () => githubCapability,
    exchange: () => ({ status: 400, json: { detail: 'invalid or expired oauth ticket' } }),
  })
  await expired.page.goto(origin + '/auth/complete?ticket=used-ticket', { waitUntil: 'domcontentloaded' })
  await expect(expired.page).toHaveURL(/\/login\?auth_error=/)
  await expect(expired.page.getByRole('alert')).toContainText('expired or was already used')
  await expect(expired.page.getByLabel('Email', { exact: true })).toBeVisible()
})

test('completion exchanges the one-use ticket once, waits for the PDO session, then loads Projects in a fresh document and stays signed in', async t => {
  let exchangeCalls = 0
  let sessionEstablished = false
  let releaseExchange
  let releaseAccount
  const exchangeGate = new Promise(resolve => {
    releaseExchange = resolve
  })
  const accountGate = new Promise(resolve => {
    releaseAccount = resolve
  })
  const { page, calls } = await visit(t, {
    providers: () => githubCapability,
    exchange: () => {
      exchangeCalls += 1
      return exchangeGate
    },
    account: () =>
      sessionEstablished ? { json: account } : accountGate.then(() => {
        sessionEstablished = true
        return { json: account }
      }),
    projects: () => ({ json: { items: [] } }),
  })
  await page.goto(origin + '/auth/complete?ticket=one-use-ticket', { waitUntil: 'domcontentloaded' })
  await expect(page.getByRole('status', { name: 'Completing sign-in' })).toBeVisible()
  await expect.poll(() => exchangeCalls).toBe(1)
  await page.waitForTimeout(300)
  assert.equal(exchangeCalls, 1, 'the single-use ticket is exchanged exactly once')
  assert.equal(new URL(page.url()).pathname, '/auth/complete', 'no navigation before the exchange resolves')

  releaseExchange({ json: account })
  await page.waitForTimeout(300)
  assert.equal(new URL(page.url()).pathname, '/auth/complete', 'no navigation before the PDO session resolves')
  releaseAccount()
  await expect(page).toHaveURL(origin + '/o/oauth-org/projects')
  await expect(page.getByRole('status', { name: 'Checking your session' })).toHaveCount(0)
  await expect(page.getByText('No projects yet')).toBeVisible()
  assert.deepEqual(
    calls.filter(call => call.path === '/auth/oauth/exchange').map(call => JSON.parse(call.body)),
    [{ ticket: 'one-use-ticket' }],
  )

  await page.reload({ waitUntil: 'domcontentloaded' })
  await expect(page).toHaveURL(origin + '/o/oauth-org/projects')
  await expect(page.getByText('No projects yet')).toBeVisible()

  await page.goto(origin + '/auth/complete?ticket=second-ticket', { waitUntil: 'domcontentloaded' })
  await expect(page).toHaveURL(origin + '/o/oauth-org/projects')
  await expect(page.getByText('No projects yet')).toBeVisible()
  assert.equal(calls.filter(call => call.path === '/auth/oauth/exchange').length, 2)
})
