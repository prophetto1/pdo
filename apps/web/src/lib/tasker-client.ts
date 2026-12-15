import { uploadFileToLibrary } from '@/lib/library-api'
import { pdoApiUrl, pdoJson } from '@/lib/pdo-api'

type Scope = { organizationPublicId: string; projectPublicId: string }
type SessionScope = Scope & { accountUserId: string }
type Role = 'owner' | 'editor' | 'viewer'
export type TaskerMember = {
  id: string
  userId: string
  role: Role
  user: { id: string; name: string }
}

function taskerOrigin(value: unknown) {
  if (typeof value !== 'string' || !value.trim()) return null
  try {
    const url = new URL(value.trim())
    if (value.trim().replace(/\/$/, '') !== url.origin) return null
    if (url.protocol === 'https:' ||
        (url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname))) return url.origin
  } catch {
    return null
  }
  return null
}

export const pdoTaskerOrigin = taskerOrigin(import.meta.env.VITE_PDO_TASKER_ORIGIN)

function taskerAuthorityPath(scope: Scope) {
  return `/api/o/${encodeURIComponent(scope.organizationPublicId)}/projects/${encodeURIComponent(scope.projectPublicId)}/tasker`
}

export function readProjectTaskerMembers(scope: Scope, signal: AbortSignal) {
  return pdoJson<{ items: TaskerMember[] }>(`${taskerAuthorityPath(scope)}/members`, { signal })
}

export function createPdoTaskerSession(origin: string, scope: SessionScope, lifetime: AbortSignal) {
  let current: Promise<Role> | undefined

  async function establish(): Promise<Role> {
    lifetime.throwIfAborted()
    const { authorization_code } = await pdoJson<{ authorization_code: string }>(
      `${taskerAuthorityPath(scope)}/authorization-codes`, { method: 'POST', signal: lifetime },
    )
    lifetime.throwIfAborted()
    const response = await fetch(`${origin}/api/auth/exchange`, {
      method: 'POST',
      credentials: 'include',
      cache: 'no-store',
      redirect: 'error',
      signal: lifetime,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ authorizationCode: authorization_code, client: 'browser' }),
    })
    if (!response.ok) throw new Error('The Tasks session could not start.')
    const { context } = await response.json()
    if (context?.userId !== scope.accountUserId ||
        context.organizationPublicId !== scope.organizationPublicId ||
        context.projectPublicId !== scope.projectPublicId ||
        !['owner', 'editor', 'viewer'].includes(context.membershipRole)) {
      throw new Error('The Tasks session did not match this project.')
    }
    return context.membershipRole
  }

  function getSession() {
    if (!current) {
      const next = establish().catch((error) => {
        if (current === next) current = undefined
        throw error
      })
      current = next
    }
    return current
  }

  function invalidate() { current = undefined }

  async function transport(input: RequestInfo | URL, init?: RequestInit) {
    const request = new Request(input, init)
    if (new URL(request.url).origin !== origin) throw new Error('Wrong Tasker service origin.')
    request.headers.set('X-Lia-Organization-Public-Id', scope.organizationPublicId)
    request.headers.set('X-Lia-Project-Public-Id', scope.projectPublicId)
    const signal = AbortSignal.any([lifetime, request.signal])
    const sameSession = getSession()
    await sameSession
    const first = new Request(request, { signal, credentials: 'include', redirect: 'error' })
    const retry = first.clone()
    const response = await fetch(first)
    if (response.status !== 401) {
      void retry.body?.cancel().catch(() => {})
      return response
    }
    // The service issues 401 before a task write. Concurrent requests share
    // one refresh and the retried request keeps its original command key.
    if (current === sameSession) invalidate()
    await getSession()
    return fetch(retry)
  }

  async function withCookieSession<T>(operation: () => Promise<T>) {
    await getSession()
    lifetime.throwIfAborted()
    return operation()
  }

  return { getSession, invalidate, transport, withCookieSession }
}

export function taskerAssetUploader(scope: Scope, signal: AbortSignal) {
  return async ({ file }: { file: File }) => {
    const { asset } = await uploadFileToLibrary(scope.organizationPublicId, scope.projectPublicId, file, { signal })
    return { url: pdoApiUrl(`${taskerAuthorityPath(scope)}/assets/${encodeURIComponent(asset.id)}`) }
  }
}
