// Auth wiring for the public auth pages. Talks to PDO's own FastAPI
// /auth/* endpoints (argon2 + revocable DB sessions), with no external
// auth service acting as the browser session broker.
// Browser sessions ride HttpOnly cookies; unsafe methods include CSRF headers.
import { pdoApiUrl, pdoFetch, clearLegacyAuthStorage, isLocalPdoRuntime } from '@/lib/pdo-api'
import { persistSessionScopeFromAuth } from '@/lib/session-scope'

export type AuthUser = { id: string; email: string; display_name: string }
export type AuthOrganization = { public_id: string; name: string; tier: string }
export type AuthProject = { id: string; project_id: string; name: string; is_default: boolean }
export type AuthChatSession = {
  session_hash: string
  chat_hash?: string | null
  title: string
  mode: string
  project_id: string
}
export type AuthSession = {
  expires_at: string | null
  user: AuthUser
  organization?: AuthOrganization
  project?: AuthProject
  chat_session?: AuthChatSession
  default_route?: string
}
export type LocalOwnerSetupStatus = { setup_required: boolean }
export type Auth0Connection = 'google-oauth2' | 'github' | 'windowslive'
export type OAuthProviderCapability = {
  id: string
  label: string
  connection: string
}
export type OAuthCapabilities = { providers: OAuthProviderCapability[] }

export class AuthError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

async function authFetch<T>(path: string, init: RequestInit): Promise<T> {
  const headers = new Headers(init.headers)
  if (init.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const response = await pdoFetch(path, {
    ...init,
    headers,
  })
  const payload = await response.json().catch(() => null)
  if (!response.ok) {
    const detail =
      payload && typeof payload === 'object' && 'detail' in payload
        ? String((payload as { detail: unknown }).detail)
        : `Request failed (${response.status})`
    throw new AuthError(detail, response.status)
  }
  return payload as T
}

export async function signup(input: {
  email: string
  password: string
  displayName?: string
}): Promise<AuthSession> {
  const session = await authFetch<AuthSession>('/auth/signup', {
    method: 'POST',
    body: JSON.stringify({
      email: input.email,
      password: input.password,
      display_name: input.displayName ?? '',
    }),
  })
  persistSessionScopeFromAuth(session)
  return session
}

export async function login(input: { email: string; password: string }, ownerActivation?: string): Promise<AuthSession> {
  if (ownerActivation && (
    window.location.origin !== 'https://pdo101.pages.dev' ||
    new URL(pdoApiUrl('/auth/login'), window.location.origin).origin !== 'https://pdo-leg10bench-api.fly.dev'
  )) throw new AuthError('Owner activation requires the hosted PDO sign-in page.', 403)
  const session = await authFetch<AuthSession>('/auth/login', {
    method: 'POST',
    body: JSON.stringify(input),
    ...(ownerActivation && {
      headers: { Authorization: 'PDO-Owner-Activation ' + ownerActivation },
      redirect: 'error',
      referrerPolicy: 'no-referrer',
    }),
  })
  persistSessionScopeFromAuth(session)
  return session
}

const localOwnerSetupStatusPath = '/auth/local-owner/setup-status'

export function shouldCheckLocalOwnerSetup(
  pageUrl: string,
  setupUrl = pdoApiUrl(localOwnerSetupStatusPath),
): boolean {
  return isLocalPdoRuntime(pageUrl, setupUrl)
}

export async function fetchLocalOwnerSetupStatus(): Promise<LocalOwnerSetupStatus> {
  try {
    return await authFetch<LocalOwnerSetupStatus>(localOwnerSetupStatusPath, { method: 'GET' })
  } catch (error) {
    if (
      error instanceof AuthError &&
      error.status === 403 &&
      error.message === 'single-owner setup is disabled'
    ) {
      return { setup_required: false }
    }
    throw error
  }
}

export async function setupLocalOwner(input: {
  email: string
  password: string
  displayName?: string
}): Promise<AuthSession> {
  const session = await authFetch<AuthSession>('/auth/local-owner/setup', {
    method: 'POST',
    body: JSON.stringify({
      email: input.email,
      password: input.password,
      display_name: input.displayName ?? '',
    }),
  })
  persistSessionScopeFromAuth(session)
  return session
}

export async function logout(): Promise<void> {
  try {
    await authFetch('/auth/logout', { method: 'POST' })
  } finally {
    clearLegacyAuthStorage()
  }
}

/** Public discovery of the sign-in providers this deployment enables. */
export async function fetchOAuthCapabilities(): Promise<OAuthCapabilities> {
  return authFetch<OAuthCapabilities>('/auth/oauth/providers', { method: 'GET' })
}

/** OAuth start endpoint (a 302 redirect on the backend) — navigate the browser to it. */
export function oauthStartUrl(
  provider: 'auth0',
  next?: string | null,
  options?: { connection?: string | null },
): string {
  const search = new URLSearchParams()
  if (next && next.startsWith('/') && !next.startsWith('//')) {
    search.set('next', next)
  }
  if (options?.connection) {
    search.set('connection', options.connection)
  }
  const query = search.toString()
  return pdoApiUrl(`/auth/oauth/${provider}${query ? `?${query}` : ''}`)
}

export async function exchangeOAuthTicket(ticket: string): Promise<AuthSession> {
  const session = await authFetch<AuthSession>('/auth/oauth/exchange', {
    method: 'POST',
    body: JSON.stringify({ ticket }),
  })
  persistSessionScopeFromAuth(session)
  return session
}

export { clearLegacyAuthStorage }
