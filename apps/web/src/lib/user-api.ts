import { getCsrfToken, pdoJson, PdoApiError } from '@/lib/pdo-api'
import {
  ActiveContextWriteQueue,
  StaleActiveContextError,
} from '@/lib/active-context-write-queue'
import type {
  AuthChatSession,
  AuthOrganization,
  AuthProject,
  AuthUser,
} from '@/lib/auth-api'
import { canonicalOrganizationPublicId } from '@/lib/route-segments'
import { currentOrganizationProjectScopeFromPath } from '@/lib/workspace-path'

export type UserAccount = {
  user: AuthUser
  organization?: AuthOrganization
  project?: AuthProject
  chat_session?: AuthChatSession
  default_route?: string
}

function currentRouteOrganization() {
  if (typeof window === 'undefined') return null
  return currentOrganizationProjectScopeFromPath(window.location.pathname)?.organizationPublicId ?? null
}

// One session-scoped FIFO shared by room active-context writes and deliberate organization switches.
const activeContextWriteQueue = new ActiveContextWriteQueue({ currentRouteOrganization })

function assertActiveContextSession(expectedCsrfToken: string) {
  if (!expectedCsrfToken || getCsrfToken() !== expectedCsrfToken) {
    throw new Error('The authenticated session changed before the active context was saved.')
  }
}

export type OrganizationMembership = AuthOrganization & {
  role: 'owner' | 'admin' | 'member'
}

export type UserOrganizationsResponse = {
  organizations: OrganizationMembership[]
  create_organization_from?: string | null
}

export function listUserOrganizations(signal?: AbortSignal) {
  return pdoJson<UserOrganizationsResponse>('/api/user/organizations', { signal })
}

export function createUserOrganization(input: {
  name: string
  expectedOrganizationPublicId: string
  idempotencyKey: string
}) {
  return pdoJson<{ organization: OrganizationMembership }>('/api/user/organizations', {
    method: 'POST',
    headers: { 'Idempotency-Key': input.idempotencyKey },
    body: JSON.stringify({
      name: input.name,
      expected_organization_public_id: input.expectedOrganizationPublicId,
    }),
  })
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
  return activeContextWriteQueue.enqueueContextWrite(input.organizationPublicId, async () => {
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
  }, input.signal)
}

export type ActiveOrganizationSwitchErrorKind = 'stale' | 'rejected' | 'uncertain'

export class ActiveOrganizationSwitchError extends Error {
  readonly kind: ActiveOrganizationSwitchErrorKind
  readonly status?: number
  readonly account?: UserAccount
  readonly requestId: string

  constructor(
    kind: ActiveOrganizationSwitchErrorKind,
    message: string,
    options: { status?: number; account?: UserAccount; requestId: string; cause?: unknown },
  ) {
    super(message, options.cause === undefined ? undefined : { cause: options.cause })
    this.name = 'ActiveOrganizationSwitchError'
    this.kind = kind
    this.status = options.status
    this.account = options.account
    this.requestId = options.requestId
  }
}

function rejectionMessage(error: unknown, status?: number) {
  if (status === 404) return 'This organization is not available for your account.'
  if (status === 409) return 'PDO could not establish the new organization context. Try again.'
  return error instanceof Error && error.message.trim()
    ? error.message
    : 'The organization could not be switched.'
}

/**
 * Deliberately switch the session organization through the existing endpoint.
 * Dispatch is serialized after earlier room writes; the full same-principal account is re-read
 * after every dispatched attempt (including 409/ambiguous transport failures) before concluding.
 */
export async function setUserActiveOrganization(input: {
  organizationPublicId: string
  expectedUserId: string
  expectedCsrfToken?: string
  requestId: string
  isCurrent: () => boolean
}): Promise<UserAccount> {
  const expectedCsrfToken = input.expectedCsrfToken ?? getCsrfToken()
  const targetOrganization = input.organizationPublicId.trim()
  const sameCurrent = () => input.isCurrent() && getCsrfToken() === expectedCsrfToken
  try {
    return await activeContextWriteQueue.enqueueOrganizationSwitch({
      organizationPublicId: targetOrganization,
      isCurrent: sameCurrent,
      dispatch: async () => {
        try {
          assertActiveContextSession(expectedCsrfToken)
        } catch (error) {
          throw new ActiveOrganizationSwitchError('stale', 'The authenticated session changed before the switch.', {
            requestId: input.requestId, cause: error,
          })
        }
        // Verify selected eligible organization from the existing membership API at dispatch.
        let memberships: { organizations: OrganizationMembership[] }
        try {
          memberships = await listUserOrganizations()
        } catch (error) {
          throw new ActiveOrganizationSwitchError('rejected', 'Could not verify organization access. Try again.', {
            requestId: input.requestId, cause: error,
          })
        }
        const eligible = memberships.organizations.some((organization) =>
          canonicalOrganizationPublicId(organization.public_id) === canonicalOrganizationPublicId(targetOrganization))
        if (!eligible) {
          throw new ActiveOrganizationSwitchError('rejected', 'This organization is not available for your account.', {
            requestId: input.requestId,
          })
        }
        if (!sameCurrent()) {
          throw new ActiveOrganizationSwitchError('stale', 'The organization-switch intent is no longer current.', {
            requestId: input.requestId,
          })
        }

        let patchError: unknown = null
        let patchStatus: number | undefined
        try {
          await pdoJson<unknown>('/api/user/active-organization', {
            method: 'PATCH',
            body: JSON.stringify({ organization_public_id: targetOrganization }),
          })
        } catch (error) {
          patchError = error
          patchStatus = error instanceof PdoApiError ? error.status : undefined
        }

        // PDO may commit the organization before project-context restoration fails, so reconcile the
        // full account on every dispatched attempt instead of inferring rollback from HTTP status.
        let account: UserAccount
        try {
          account = await fetchUserAccount()
        } catch (error) {
          throw new ActiveOrganizationSwitchError('uncertain',
            'We could not verify the organization switch. Retry the account check or reload PDO.', {
              requestId: input.requestId, status: patchStatus, cause: error,
            })
        }
        try {
          assertActiveContextSession(expectedCsrfToken)
        } catch (error) {
          throw new ActiveOrganizationSwitchError('uncertain',
            'The signed-in session changed while checking the organization switch. Reload PDO to continue.', {
              requestId: input.requestId, status: patchStatus, cause: error,
            })
        }
        if (account.user.id !== input.expectedUserId) {
          throw new ActiveOrganizationSwitchError('uncertain',
            'The signed-in account changed while switching organizations. Reload PDO to continue.', {
              requestId: input.requestId, status: patchStatus,
            })
        }
        if (account.organization
          && canonicalOrganizationPublicId(account.organization.public_id) === canonicalOrganizationPublicId(targetOrganization)) {
          return account
        }
        throw new ActiveOrganizationSwitchError('rejected', rejectionMessage(patchError, patchStatus), {
          requestId: input.requestId, status: patchStatus, account,
        })
      },
    })
  } catch (error) {
    if (error instanceof StaleActiveContextError) {
      throw new ActiveOrganizationSwitchError('stale', error.message, { requestId: input.requestId, cause: error })
    }
    throw error
  }
}
