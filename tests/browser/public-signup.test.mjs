import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import path from 'node:path'
import { after, before, test } from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { chromium, expect } from '@playwright/test'

const web = fileURLToPath(new URL('../../apps/web/', import.meta.url))
const requireWeb = createRequire(path.join(web, 'package.json'))
const { preview } = await import(pathToFileURL(requireWeb.resolve('vite')).href)
let browser
let server
let origin

before(async () => {
  server = await preview({ root: web, logLevel: 'error', preview: { host: '127.0.0.1', port: 0 } })
  origin = 'http://127.0.0.1:' + server.httpServer.address().port
  browser = await chromium.launch()
})

after(async () => {
  await browser?.close()
  await server?.close()
})

const signedOut = () => ({ status: 401, json: { detail: 'missing session credential' } })
const account = {
  user: { id: 'signup-user', email: 'signup@example.test', display_name: 'Signup User' },
  organization: { public_id: 'signup-test', name: "Signup User's organization", tier: 'free' },
  default_route: '/o/signup-test/projects',
}

async function visit(t, handlers = {}) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' })
  t.after(() => context.close())
  const calls = []
  await context.route('**/*', async route => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.origin !== origin) return route.abort()
    if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/auth/')) {
      calls.push({ method: request.method(), path: url.pathname, body: request.postData() })
      let result
      if (url.pathname === '/api/user/account') result = handlers.account ? handlers.account() : signedOut()
      else if (url.pathname === '/auth/signup') result = handlers.signup ? handlers.signup() : { status: 404, json: {} }
      else if (url.pathname === '/auth/local-owner/setup-status') result = { json: { setup_required: false } }
      else if (url.pathname === '/api/o/signup-test/projects') result = handlers.projects ? handlers.projects() : { json: { items: [] } }
      else result = { status: 404, json: {} }
      if (result === 'pending') return
      if (typeof result === 'function') result = await result()
      return route.fulfill(result)
    }
    return route.continue()
  })
  const page = await context.newPage()
  return { page, calls }
}

async function fillForm(page, { displayName = 'Signup User', email = 'signup@example.test', password = 'correct-horse-8' } = {}) {
  if (displayName) await page.getByLabel('Display name (optional)').fill(displayName)
  await page.getByLabel('Email', { exact: true }).fill(email)
  await page.getByLabel('Password', { exact: true }).fill(password)
}

test('a signed-out visitor can reach account creation from the public landing page', async t => {
  const { page, calls } = await visit(t)
  await page.goto(origin + '/', { waitUntil: 'domcontentloaded' })
  await page.getByRole('link', { name: 'Create account', exact: true }).click()
  await expect(page).toHaveURL(origin + '/signup')
  await expect(page.getByText('Create your PDO account')).toBeVisible()
  await expect(page.getByLabel('Display name (optional)')).toBeVisible()
  await expect(page.getByLabel('Email', { exact: true })).toBeVisible()
  await expect(page.getByLabel('Password', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Create account' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Sign in', exact: true })).toHaveAttribute('href', '/login')
  assert.equal(calls.filter(call => call.path === '/auth/signup').length, 0)
})

test('/register resolves to the account page', async t => {
  const { page } = await visit(t)
  await page.goto(origin + '/register', { waitUntil: 'domcontentloaded' })
  await expect(page).toHaveURL(origin + '/signup')
  await expect(page.getByLabel('Email', { exact: true })).toBeVisible()
})

test('creating an account signs the visitor in and lands in their empty Projects list', async t => {
  let created = false
  const { page, calls } = await visit(t, {
    signup: () => {
      created = true
      return { status: 201, json: account }
    },
    account: () => (created ? { json: account } : signedOut()),
    projects: () => ({ json: { items: [] } }),
  })
  await page.goto(origin + '/signup', { waitUntil: 'domcontentloaded' })
  await fillForm(page)
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page).toHaveURL(origin + '/o/signup-test/projects')
  await expect(page.getByText('No projects yet')).toBeVisible()
  const signupCall = calls.find(call => call.path === '/auth/signup')
  assert.equal(signupCall.method, 'POST')
  assert.deepEqual(JSON.parse(signupCall.body), {
    email: 'signup@example.test',
    password: 'correct-horse-8',
    display_name: 'Signup User',
  })
})

test('a deployment that disables signup shows the refusal and keeps sign-in available', async t => {
  const { page } = await visit(t, {
    signup: () => ({ status: 403, json: { detail: 'self-service signup is disabled' } }),
  })
  await page.goto(origin + '/signup', { waitUntil: 'domcontentloaded' })
  await fillForm(page)
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page.getByRole('alert')).toContainText('Self-service signup is disabled for this PDO deployment.')
  await expect(page).toHaveURL(origin + '/signup')
  await expect(page.getByRole('link', { name: 'Sign in', exact: true })).toHaveAttribute('href', '/login')
})

test('an already registered email points back to sign-in', async t => {
  const { page } = await visit(t, {
    signup: () => ({ status: 409, json: { detail: 'email is already registered' } }),
  })
  await page.goto(origin + '/signup', { waitUntil: 'domcontentloaded' })
  await fillForm(page)
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page.getByRole('alert')).toContainText('That email is already registered.')
  await expect(page.getByRole('link', { name: 'Sign in', exact: true })).toBeVisible()
})

test('a signed-in visitor goes straight to the organization Projects list', async t => {
  const { page } = await visit(t, {
    account: () => ({ json: account }),
    projects: () => ({ json: { items: [] } }),
  })
  await page.goto(origin + '/signup', { waitUntil: 'domcontentloaded' })
  await expect(page).toHaveURL(origin + '/o/signup-test/projects')
  await expect(page.getByText('No projects yet')).toBeVisible()
})

test('a failed session check after creation offers sign-in instead of claiming failure', async t => {
  let created = false
  const { page } = await visit(t, {
    signup: () => {
      created = true
      return { status: 201, json: account }
    },
    account: () => (created ? { status: 503, json: { detail: 'unavailable' } } : signedOut()),
  })
  await page.goto(origin + '/signup', { waitUntil: 'domcontentloaded' })
  await fillForm(page)
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page.getByText('Account created')).toBeVisible()
  await expect(page.getByText('Your PDO account is ready.')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Sign in', exact: true })).toHaveAttribute('href', '/login')
})

test('a short password is stopped by the form before any request', async t => {
  const { page, calls } = await visit(t)
  await page.goto(origin + '/signup', { waitUntil: 'domcontentloaded' })
  await fillForm(page, { password: 'short' })
  await page.getByRole('button', { name: 'Create account' }).click()
  await expect(page).toHaveURL(origin + '/signup')
  assert.equal(calls.filter(call => call.path === '/auth/signup').length, 0)
})
