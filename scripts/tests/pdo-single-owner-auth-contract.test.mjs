import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import vm from 'node:vm'
import { fileURLToPath, pathToFileURL } from 'node:url'

const read = (path) => readFileSync(new URL(`../../${path}`, import.meta.url), 'utf8')

test('local owner discovery and setup status preserve ordinary sign-in', async (t) => {
  const web = new URL('../../apps/web/', import.meta.url)
  const requireWeb = createRequire(new URL('package.json', web))
  const { createServer } = await import(pathToFileURL(requireWeb.resolve('vite')).href)
  const server = await createServer({
    root: fileURLToPath(web),
    appType: 'custom',
    logLevel: 'silent',
    server: { middlewareMode: true },
  })
  try {
    const { AuthError, fetchLocalOwnerSetupStatus, shouldCheckLocalOwnerSetup } = await server.ssrLoadModule('/src/lib/auth-api.ts')
    const hostedPage = 'https://pdo101.pages.dev/login'
    const hostedApi = 'https://pdo-leg10bench-api.fly.dev/auth/local-owner/setup-status'
    const localPage = 'http://127.0.0.1:8800/login'
    const localApi = 'http://localhost:8840/auth/local-owner/setup-status'
    for (const [page, api, expected] of [
      [hostedPage, hostedApi, false],
      [hostedPage, '/auth/local-owner/setup-status', false],
      [hostedPage, localApi, false],
      [localPage, hostedApi, false],
      [localPage, localApi, true],
      [localPage, '/auth/local-owner/setup-status', true],
      ['http://LOCALHOST.:8800/login', 'http://[::1]:8840', true],
      ['http://[0:0:0:0:0:0:0:1]:8800/login', 'http://127.1:8840', true],
      ['https://localhost.example/login', localApi, false],
      [localPage, 'https://127.0.0.1.example', false],
      ['file:///login', localApi, false],
      [localPage, 'ftp://127.0.0.1', false],
      ['invalid', localApi, false],
    ]) {
      assert.equal(shouldCheckLocalOwnerSetup(page, api), expected, `${page} → ${api}`)
    }
    let status = 403
    let body = { detail: 'single-owner setup is disabled' }
    t.mock.method(globalThis, 'fetch', async (url, init) => {
      assert.match(String(url), /\/auth\/local-owner\/setup-status$/)
      assert.equal(init.method, 'GET')
      return Response.json(body, { status })
    })

    assert.deepEqual(await fetchLocalOwnerSetupStatus(), { setup_required: false })

    body = { detail: 'permission denied' }
    await assert.rejects(fetchLocalOwnerSetupStatus(), error =>
      error instanceof AuthError && error.status === 403 && error.message === 'permission denied',
    )

    status = 503
    body = { detail: 'service unavailable' }
    await assert.rejects(fetchLocalOwnerSetupStatus(), error =>
      error instanceof AuthError && error.status === 503,
    )

    status = 200
    body = { setup_required: true }
    assert.deepEqual(await fetchLocalOwnerSetupStatus(), { setup_required: true })
  } finally {
    await server.close()
  }
})

test('the public login form skips setup discovery and preserves local recovery', () => {
  const route = read('apps/web/src/routes/login.tsx')
  assert.match(route, /shouldCheckLocalOwnerSetup\(window\.location\.href\)/)
  assert.match(route, /setupRequired = checkLocalSetup \? localSetupRequired : false/)
  const guardedEffect = route.slice(route.indexOf('useEffect(() =>'), route.indexOf('}, [checkLocalSetup'))
  assert.match(guardedEffect, /if \(!checkLocalSetup \|\| isSessionChecking \|\| isAuthenticated\) return[\s\S]+fetchLocalOwnerSetupStatus\(\)/)
  assert.match(guardedEffect, /caught\.status === 409[\s\S]+Owner setup needs attention/)
  assert.match(route, /: await login\(\{ email: email\.trim\(\), password \}, hostedGrant \?\? undefined\)/)
})

test('the first document script removes the activation fragment before app or asset loading', () => {
  const document = read('apps/web/index.html')
  const capture = document.match(/<script>([\s\S]*?)<\/script>/)
  assert.ok(capture && capture.index < document.indexOf('<link') && capture.index < document.indexOf('type="module"'))
  const token = 'x'.repeat(43)
  for (const [origin, pathname, hash, grant] of [
    ['https://pdo101.pages.dev', '/login', '#owner-activation=' + token, token],
    ['https://pdo101.pages.dev', '/login', '#owner-activation=short', null],
    ['https://pdo101.pages.dev', '/login', '#owner-activation=' + token + '&owner-activation=' + token, null],
    ['https://dev.pdo101.pages.dev', '/login', '#owner-activation=' + token, null],
    ['https://pdo101.pages.dev', '/other', '#owner-activation=' + token, null],
    ['https://pdo101.pages.dev', '/login', '#ordinary', null],
  ]) {
    const window = new EventTarget()
    const changes = []
    const history = { state: { idx: 0 }, replaceState: (...args) => changes.push(args) }
    vm.runInNewContext(capture[1], {window, history, Event, URLSearchParams, location: {origin, pathname, hash, search:'?next=%2F'}})
    assert.deepEqual(changes, hash === '#ordinary' ? [] : [[history.state, '', origin + pathname + '?next=%2F']])
    assert.equal(window.takePdoOwnerActivation?.() ?? null, grant)
    assert.equal(window.takePdoOwnerActivation, undefined)
  }
})

test('the browser never auto-mints a local owner session', () => {
  const provider = read('apps/web/src/components/auth/AuthProvider.tsx')
  assert.doesNotMatch(provider, /mintLocalSession/)
  assert.match(provider, /fetchUserAccount/)
  assert.match(provider, /AUTH_UNAUTHORIZED_EVENT/)
})

test('hosted activation uses the existing session transport and clears the one-use handoff', () => {
  const client = read('apps/web/src/lib/auth-api.ts')
  const activation = read('apps/web/src/lib/hosted-owner-activation.ts')
  const route = read('apps/web/src/routes/login.tsx')
  assert.match(client, /window\.location\.origin !== 'https:\/\/pdo101\.pages\.dev'/)
  assert.match(client, /origin !== 'https:\/\/pdo-leg10bench-api\.fly\.dev'/)
  assert.match(client, /Authorization: 'PDO-Owner-Activation ' \+ ownerActivation/)
  assert.match(client, /redirect: 'error'/)
  assert.doesNotMatch(activation, /localStorage|sessionStorage|document\.cookie/)
  assert.match(activation, /pagehide.*clearHostedOwnerActivation/)
  assert.match(route, /Choose a new password/)
  assert.match(route, /Confirm new password/)
  assert.match(route, /Use password sign-in/)
})

test('protected routes redirect once to login with a safe next path', () => {
  const gate = read('apps/web/src/components/auth/RequireAuth.tsx')
  assert.doesNotMatch(gate, /auth_retry/)
  assert.doesNotMatch(gate, /useEffect/)
  assert.match(gate, /APP_ROUTES\.login/)
  assert.match(gate, /encodeURIComponent\(location\.pathname \+ location\.search \+ location\.hash\)/)
})

test('the browser account flow uses the public signup client and keeps /register an alias', () => {
  const signup = read('apps/web/src/routes/signup.tsx')
  const login = read('apps/web/src/routes/login.tsx')
  const landing = read('apps/web/src/routes/landing.tsx')
  const main = read('apps/web/src/main.tsx')
  assert.match(signup, /<PublicAuthShell/)
  assert.match(signup, /await signup\(\{/)
  assert.match(signup, /await establishSession\(\)/)
  assert.match(signup, /authRedirectDestination\(session, next\)/)
  assert.match(signup, /status === 403/)
  assert.match(signup, /status === 409/)
  assert.doesNotMatch(signup, /PDO_SINGLE_OWNER|single_owner_enabled/)
  assert.match(login, /\{!choosingPassword \? \(\s*<p className="pdo-login-switch">[\s\S]*?to=\{signupPath\}/)
  assert.match(landing, /<Link[^>]*to=\{APP_ROUTES\.signup\}[^>]*>\s*Create account\s*<\/Link>/)
  assert.match(main, /path: '\/register', element: <Navigate to=\{APP_ROUTES\.signup\} replace \/>/)
})

test('checked-in auth enables multi-tenant signup and disables passwordless local sign-in', () => {
  const auth = read('services/api/config.toml').split(/^\[/m).find((section) => section.startsWith('auth]'))
  assert.ok(auth, 'checked-in configuration must declare an auth section')
  assert.match(auth, /^internal_open = false$/m)
  assert.match(auth, /^single_owner = false$/m)
})

test('OAuth sign-in stays hidden unless the server advertises an enabled provider', () => {
  const client = read('apps/web/src/lib/auth-api.ts')
  const buttons = read('apps/web/src/components/auth/oauth-buttons.tsx')
  const login = read('apps/web/src/routes/login.tsx')
  const signup = read('apps/web/src/routes/signup.tsx')
  assert.match(client, /fetchOAuthCapabilities\(\)[\s\S]*\/auth\/oauth\/providers/)
  assert.doesNotMatch(buttons, /google-oauth2|windowslive|Continue with Google|Continue with Microsoft/)
  assert.match(buttons, /if \(providers\.length === 0\) return null/)
  assert.match(buttons, /oauthStartUrl\('auth0', next, \{ connection: provider\.connection \}\)/)
  assert.match(login, /useOAuthProviders\(\)/)
  assert.match(login, /\{!choosingPassword && oauthProviders\.length > 0 \? \(/)
  assert.match(login, /<OAuthButtons providers=\{oauthProviders\} next=\{next\} appearance="tiles" \/>/)
  assert.match(signup, /useOAuthProviders\(\)/)
  assert.match(signup, /\{oauthProviders\.length > 0 \? \(/)
  assert.match(signup, /<OAuthButtons providers=\{oauthProviders\} next=\{next\} appearance="tiles" \/>/)
})

test('the OAuth completion route exchanges a ticket once, confirms the session and loads the destination as a fresh document', () => {
  const complete = read('apps/web/src/routes/auth-complete.tsx')
  const login = read('apps/web/src/routes/login.tsx')
  assert.match(complete, /const pendingExchanges = new Map/)
  assert.match(complete, /const session = await exchangeTicketOnce\(ticket\)/)
  assert.match(complete, /const destination = authRedirectDestination\(session, next\)/)
  assert.match(complete, /await establishSession\(\)[\s\S]*window\.location\.replace\(destination\)/)
  assert.doesNotMatch(complete, /completedDestination/)
  assert.match(complete, /expired or was already used/)
  assert.match(login, /params\.get\('auth_error'\)/)
  assert.match(login, /\[callbackError, setCallbackError\]/)
  assert.match(login, /error \?\? callbackError/)
})
