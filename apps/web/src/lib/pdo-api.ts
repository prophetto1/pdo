import { clearSessionScope } from '@/lib/session-scope'

declare global {
  interface Window {
    __SESSION_TOKEN__?: string
  }
}

const CSRF_COOKIE_NAME = 'pdo_csrf'
const CSRF_HEADER_NAME = 'X-CSRF-Token'
export const AUTH_UNAUTHORIZED_EVENT = 'pdo:auth-unauthorized'
let responseCsrfToken = ''

/** Clear legacy bearer-token storage from older product builds. */
export function clearLegacyAuthStorage() {
  if (typeof window === 'undefined') return
  responseCsrfToken = ''
  clearSessionScope()
  delete window.__SESSION_TOKEN__
}

export function getCsrfToken(): string {
  const api = pdoApiUrl('/')
  if (typeof window !== 'undefined' && /^https?:\/\//i.test(api)) {
    const origin = new URL(api)
    if (origin.hostname !== window.location.hostname || origin.protocol !== window.location.protocol) {
      return responseCsrfToken
    }
  }
  if (typeof document !== 'undefined') {
    const match = document.cookie.match(new RegExp(`(?:^|; )${CSRF_COOKIE_NAME}=([^;]*)`))
    if (match) return decodeURIComponent(match[1])
  }
  return responseCsrfToken
}

function captureCsrfToken(response: Response) {
  const token = response.headers.get(CSRF_HEADER_NAME)?.trim()
  if (token) responseCsrfToken = token
}

function applyFetchDefaults(headers: Headers, method: string) {
  const normalized = method.toUpperCase()
  if (normalized !== 'GET' && normalized !== 'HEAD' && normalized !== 'OPTIONS') {
    const csrf = getCsrfToken()
    if (csrf) {
      headers.set(CSRF_HEADER_NAME, csrf)
    }
  }
}

export function pdoApiUrl(path: string) {
  const configuredOrigin = import.meta.env.VITE_PDO_API_ORIGIN
  const localPageHostname =
    typeof window !== 'undefined' && ['127.0.0.1', 'localhost'].includes(window.location.hostname)
      ? window.location.hostname
      : '127.0.0.1'
  const defaultDevelopmentOrigin = import.meta.env.DEV ? `http://${localPageHostname}:8840` : ''
  const origin = (typeof configuredOrigin === 'string' ? configuredOrigin : defaultDevelopmentOrigin)
    .trim()
    .replace(/\/$/, '')

  if (!origin || /^https?:\/\//i.test(path)) {
    return path
  }

  return `${origin}${path.startsWith('/') ? path : `/${path}`}`
}

/** Host-local features require both the web page and the PDO API on loopback. */
export function isLocalPdoRuntime(pageUrl: string, apiUrl = pdoApiUrl('/')): boolean {
  try {
    const page = new URL(pageUrl)
    const api = new URL(apiUrl, page)
    return [page, api].every(({ protocol, hostname }) =>
      (protocol === 'http:' || protocol === 'https:') &&
      ['localhost', 'localhost.', '127.0.0.1', '[::1]'].includes(hostname),
    )
  } catch {
    return false
  }
}

export class PdoApiError extends Error {
  readonly code?: string
  readonly status: number

  constructor(message: string, status: number, code?: string) {
    super(message)
    this.name = 'PdoApiError'
    this.code = code
    this.status = status
  }
}

export function structuredErrorMessage(value: unknown): string | null {
  if (typeof value === 'string' && value.trim()) return value.trim()
  if (value && typeof value === 'object' && 'message' in value) {
    const message = (value as { message?: unknown }).message
    if (typeof message === 'string' && message.trim()) return message.trim()
  }
  if (value && typeof value === 'object') {
    try {
      return JSON.stringify(value)
    } catch {
      return null
    }
  }
  return value === undefined || value === null ? null : String(value)
}

function structuredErrorCode(value: unknown): string | undefined {
  if (!value || typeof value !== 'object' || !('code' in value)) return undefined
  const code = (value as { code?: unknown }).code
  return typeof code === 'string' && code.trim() ? code.trim() : undefined
}

function errorFromResponse(response: Response, payload: unknown) {
  const detail =
    payload && typeof payload === 'object' && 'detail' in payload
      ? (payload as { detail: unknown }).detail
      : payload && typeof payload === 'object' && 'error' in payload
        ? (payload as { error: unknown }).error
        : null
  const message = structuredErrorMessage(detail) ?? `Request failed with ${response.status}`
  const code = structuredErrorCode(detail)
  return new PdoApiError(message, response.status, code)
}

async function responsePayload<T>(response: Response): Promise<T | null> {
  if (response.status === 204) {
    return null
  }

  const text = await response.text()
  if (!text.trim()) {
    if (response.ok) {
      throw new PdoApiError('Expected JSON response from API', response.status)
    }
    return null
  }

  try {
    return JSON.parse(text) as T
  } catch {
    if (response.ok) {
      throw new PdoApiError('Expected JSON response from API', response.status)
    }
    return null
  }
}

function shouldBroadcastUnauthorized(path: string, response: Response) {
  if (response.status !== 401) return false
  if (path === '/api/user/account') return false
  if (path.startsWith('/auth/')) return false
  return true
}

function broadcastUnauthorized(path: string, response: Response) {
  if (typeof window === 'undefined') return
  if (!shouldBroadcastUnauthorized(path, response)) return
  window.dispatchEvent(
    new CustomEvent(AUTH_UNAUTHORIZED_EVENT, {
      detail: { path, status: response.status },
    }),
  )
}

/**
 * Low-level cookie + CSRF transport for non-JSON responses and multipart bodies.
 * Product components should consume a contract-bound lib/*-api helper instead.
 */
export async function pdoFetch(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  const headers = new Headers(init.headers)
  applyFetchDefaults(headers, init.method ?? 'GET')

  const response = await fetch(pdoApiUrl(path), {
    ...init,
    cache: 'no-store',
    credentials: 'include',
    headers,
    signal: init.signal ?? AbortSignal.timeout(30_000),
  })
  captureCsrfToken(response)
  broadcastUnauthorized(path, response)
  return response
}

async function requestJson<T>(path: string, init: RequestInit) {
  const headers = new Headers(init.headers)

  if (init.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const response = await pdoFetch(path, {
    ...init,
    headers,
  })
  const payload = await responsePayload<T>(response)
  return { payload: payload as T, response }
}

/**
 * Low-level transport ONLY. Product code should call contract-bound helpers
 * (see `pdo-api-contracts.ts` and the per-area `lib/*-api.ts` modules)
 * rather than passing raw '/api/...' string literals from components.
 * The endpoint-contracts governance boundary test enforces this.
 */
export async function pdoJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const { payload, response } = await requestJson<T>(path, init)

  if (!response.ok) {
    throw errorFromResponse(response, payload)
  }

  return payload as T
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : 'Unknown error'
}

export {}
