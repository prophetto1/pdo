import { PdoApiError, pdoJson } from '@/lib/pdo-api'
import type { UserAccount } from '@/lib/user-api'

export type AccountSecurity = {
  profile_edit_enabled: boolean
  password_enabled: boolean
  email_change_enabled: boolean
  recovery_key_enabled: boolean
}

export type ProfileChanges = {
  display_name?: string
  email?: string
  current_password?: string
}

export function fetchAccountSecurity(signal: AbortSignal) {
  return pdoJson<AccountSecurity>('/api/user/account/security', { signal })
}

export function updateAccountProfile(changes: ProfileChanges) {
  return pdoJson<UserAccount>('/api/user/account', {
    method: 'PATCH',
    body: JSON.stringify(changes),
  })
}

export function changeAccountPassword(currentPassword: string, newPassword: string) {
  return pdoJson<{ ok: true }>('/api/user/account/password', {
    method: 'POST',
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  })
}

export function generateAccountRecoveryKey(currentPassword: string) {
  return pdoJson<{ recovery_key: string }>('/api/user/account/recovery-key', {
    method: 'POST',
    body: JSON.stringify({ current_password: currentPassword }),
  })
}

export function resetAccountPassword(email: string, recoveryKey: string, newPassword: string) {
  return pdoJson<{ ok: true }>('/auth/reset-password', {
    method: 'POST',
    body: JSON.stringify({ email, recovery_key: recoveryKey, new_password: newPassword }),
  })
}

// Validation responses can contain submitted values. Display only local messages.
export function accountRequestError(error: unknown, correction: string) {
  if (error instanceof PdoApiError) {
    if (error.status === 429) return 'Too many attempts. Wait a moment before trying again.'
    if (error.status === 409) {
      return error.message === 'That sign-in email is unavailable.'
        ? 'That sign-in email is unavailable.'
        : 'Another account change is in progress. Try again.'
    }
    if (error.message === 'The current password is incorrect.') return 'The current password is incorrect.'
    if (error.message === 'Choose a different new password.') return 'Choose a different new password.'
    if (error.status >= 400 && error.status < 500) return correction
  }
  return 'Unable to confirm the change. Check your connection and try again.'
}
