import { getCsrfToken, pdoJson } from '@/lib/pdo-api'
import type {
  AuthChatSession,
  AuthOrganization,
  AuthProject,
  AuthUser,
} from '@/lib/auth-api'

export type UserAccount = {
  user: AuthUser
  organization?: AuthOrganization
  project?: AuthProject
  chat_session?: AuthChatSession
  default_route?: string
}

let activeContextWriteQueue: Promise<void> = Promise.resolve()

function assertActiveContextSession(expectedCsrfToken: string) {
  if (!expectedCsrfToken || getCsrfToken() !== expectedCsrfToken) {
    throw new Error('The authenticated session changed before the active context was saved.')
  }
}

export type OrganizationMembership = AuthOrganization & {
  role: 'owner' | 'admin' | 'member'
}

export function listUserOrganizations(signal?: AbortSignal) {
  return pdoJson<{ organizations: OrganizationMembership[] }>('/api/user/organizations', { signal })
}

export function fetchUserAccount() {
  return pdoJson<UserAccount>('/api/user/account')
}

export function setUserActiveContext(input: {
  chatHash?: string
  organizationPublicId: string
  projectPublicId: string
  signal?: AbortSignal
  sessionHash: string
}) {
  const expectedCsrfToken = getCsrfToken()
  const pending = activeContextWriteQueue.then(async () => {
    assertActiveContextSession(expectedCsrfToken)
    const account = await pdoJson<UserAccount>('/api/user/active-context', {
      method: 'PATCH',
      signal: input.signal,
      body: JSON.stringify({
        organization_public_id: input.organizationPublicId,
        project_public_id: input.projectPublicId,
        session_hash: input.sessionHash,
        ...(input.chatHash ? { chat_hash: input.chatHash } : {}),
      }),
    })
    assertActiveContextSession(expectedCsrfToken)
    return account
  })
  activeContextWriteQueue = pending.then(
    () => undefined,
    () => undefined,
  )
  return pending
}
