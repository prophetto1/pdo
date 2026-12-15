import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AuthAlerts } from '@/components/auth/auth-shell'
import { AppShell } from '@/components/layout/AppShell'
import { PageFrame, PageHeader, PageSection } from '@/components/layout/PageLayout'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import type { AuthUser } from '@/lib/auth-api'
import {
  accountRequestError,
  changeAccountPassword,
  fetchAccountSecurity,
  generateAccountRecoveryKey,
  updateAccountProfile,
  type AccountSecurity,
  type ProfileChanges,
} from '@/lib/personal-account-api'
import { QUERY_KEYS } from '@/lib/query-policy'
import type { UserAccount } from '@/lib/user-api'

type FormStatus = { busy?: boolean; error?: string; info?: string }

function AccountSection({ id, title, description, children }: {
  id: string
  title: string
  description?: string
  children: ReactNode
}) {
  return (
    <PageSection treatment="divided" aria-labelledby={id}>
      <div className="grid items-start gap-4 p-4 sm:p-5 md:grid-cols-[minmax(10rem,1fr)_minmax(0,1.6fr)] md:gap-8">
        <div>
          <h2 id={id} className="text-base font-semibold">{title}</h2>
          {description && <p className="mt-1 text-sm leading-5 text-muted-foreground">{description}</p>}
        </div>
        <div className="min-w-0">{children}</div>
      </div>
    </PageSection>
  )
}

function ProfileForm({ user, security }: { user: AuthUser; security?: AccountSecurity }) {
  const queryClient = useQueryClient()
  const [nameDraft, setNameDraft] = useState<string | null>(null)
  const [emailDraft, setEmailDraft] = useState<string | null>(null)
  const [status, setStatus] = useState<FormStatus>({})
  const editable = security?.profile_edit_enabled === true
  const emailChangeEnabled = editable && security.email_change_enabled
  const savedName = user.display_name ?? ''
  const displayName = editable ? nameDraft ?? savedName : savedName
  const email = emailChangeEnabled ? emailDraft ?? user.email : user.email
  const nameChanged = displayName.trim() !== savedName.trim()
  const emailChanged = emailChangeEnabled && email.trim().toLowerCase() !== user.email.toLowerCase()

  async function saveProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!editable || status.busy || (!nameChanged && !emailChanged)) return
    if (nameChanged && !displayName.trim()) {
      setStatus({ error: 'Enter a display name.' })
      return
    }
    const changes: ProfileChanges = {}
    if (nameChanged) changes.display_name = displayName.trim()
    if (emailChanged) {
      changes.email = email.trim()
      changes.current_password = String(new FormData(event.currentTarget).get('current_password') ?? '')
    }
    setStatus({ busy: true })
    try {
      const saved = await updateAccountProfile(changes)
      // A late response must not replace another login or a more recent project selection.
      queryClient.setQueryData<UserAccount>(QUERY_KEYS.user.account, (current) =>
        current?.user.id === saved.user.id ? { ...current, user: saved.user } : current,
      )
      setNameDraft(null)
      setEmailDraft(null)
      setStatus({ info: emailChanged && security.recovery_key_enabled
        ? 'Profile saved. Your existing recovery key works with your new sign-in email.'
        : 'Profile saved.' })
    } catch (error) {
      const correction = emailChanged
        ? 'Check your email address and current password.'
        : 'Check your display name and try again.'
      setStatus({ error: accountRequestError(error, correction) })
    }
  }

  return (
    <form method="post" aria-label={editable ? 'Edit profile' : 'Profile details'} onSubmit={saveProfile}>
      <fieldset disabled={status.busy} className="grid min-w-0 gap-4">
        <div className="grid gap-1.5">
          <Label htmlFor="account-display-name">Display name</Label>
          <Input id="account-display-name" name="display_name" autoComplete="name" maxLength={200} readOnly={!editable} value={displayName}
            onChange={(event) => {
              setNameDraft(event.target.value)
              setStatus({})
            }} />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="account-email">Email</Label>
          <Input id="account-email" name="email" type="email" autoComplete="email" maxLength={320} required
            readOnly={!emailChangeEnabled} value={email}
            onChange={(event) => {
              setEmailDraft(event.target.value)
              setStatus({})
            }} />
        </div>
        {emailChanged && (
          <div className="grid gap-1.5">
            <Label htmlFor="email-current-password">Current password to change email</Label>
            <Input id="email-current-password" name="current_password" type="password" autoComplete="current-password" maxLength={200} required />
          </div>
        )}
        {editable && (
          <>
            <AuthAlerts error={status.error} info={status.info} />
            <Button type="submit" className="justify-self-start" disabled={status.busy || (!nameChanged && !emailChanged)}>
              {status.busy ? 'Saving…' : 'Save profile'}
            </Button>
          </>
        )}
      </fieldset>
    </form>
  )
}

function ChangePasswordForm({ onChanged }: { onChanged: () => void }) {
  const [status, setStatus] = useState<FormStatus>({})

  async function changePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (status.busy) return
    const form = event.currentTarget
    const fields = new FormData(form)
    const currentPassword = String(fields.get('current_password') ?? '')
    const newPassword = String(fields.get('new_password') ?? '')
    if (newPassword !== fields.get('confirm_password')) {
      setStatus({ error: 'The new passwords do not match.' })
      return
    }
    if (newPassword === currentPassword) {
      setStatus({ error: 'Choose a password different from your current password.' })
      return
    }
    setStatus({ busy: true })
    try {
      await changeAccountPassword(currentPassword, newPassword)
      form.reset()
      onChanged()
      setStatus({ info: 'Password changed. You are still signed in. Generate and save a new recovery key.' })
    } catch (error) {
      setStatus({ error: accountRequestError(error, 'Check your current password and try again.') })
    }
  }

  return (
    <form method="post" aria-label="Change password" onSubmit={changePassword}>
      <fieldset disabled={status.busy} className="grid min-w-0 gap-4">
        <div className="grid gap-1.5">
          <Label htmlFor="password-current">Current password</Label>
          <Input id="password-current" name="current_password" type="password" autoComplete="current-password" maxLength={200} required />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="password-new">New password</Label>
          <Input id="password-new" name="new_password" type="password" autoComplete="new-password" minLength={8} maxLength={200} required />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="password-confirm">Confirm new password</Label>
          <Input id="password-confirm" name="confirm_password" type="password" autoComplete="new-password" maxLength={200} required />
        </div>
        <AuthAlerts error={status.error} info={status.info} />
        <Button type="submit" className="justify-self-start">{status.busy ? 'Changing…' : 'Change password'}</Button>
      </fieldset>
    </form>
  )
}

function RecoveryKeyForm({ keyExists, onIssued }: { keyExists: boolean; onIssued: () => void }) {
  const [status, setStatus] = useState<FormStatus>({})
  const [recoveryKey, setRecoveryKey] = useState<string | null>(null)
  const keyInput = useRef<HTMLInputElement>(null)
  const action = keyExists ? 'Replace recovery key' : 'Generate recovery key'

  useEffect(() => {
    if (!keyExists) {
      setRecoveryKey(null)
      setStatus({})
    }
  }, [keyExists])

  useEffect(() => {
    if (!recoveryKey) return
    const clearKey = () => setRecoveryKey(null)
    window.addEventListener('pagehide', clearKey)
    return () => window.removeEventListener('pagehide', clearKey)
  }, [recoveryKey])

  async function generateKey(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (status.busy) return
    const form = event.currentTarget
    const password = String(new FormData(form).get('current_password') ?? '')
    setStatus({ busy: true })
    try {
      const result = await generateAccountRecoveryKey(password)
      form.reset()
      setRecoveryKey(result.recovery_key)
      setStatus({})
      onIssued()
    } catch (error) {
      setStatus({ error: accountRequestError(error, 'Check your current password and try again.') })
    }
  }

  async function copyKey() {
    if (!recoveryKey) return
    try {
      await navigator.clipboard.writeText(recoveryKey)
      setStatus({ info: 'Recovery key copied.' })
    } catch {
      keyInput.current?.focus()
      keyInput.current?.select()
      setStatus({ info: 'Copy the selected key and save it in your password manager.' })
    }
  }

  if (recoveryKey && keyExists) {
    return (
      <div className="grid gap-3">
        <Label htmlFor="generated-recovery-key">Your recovery key</Label>
        <Input id="generated-recovery-key" ref={keyInput} readOnly value={recoveryKey} autoComplete="off"
          spellCheck={false} className="font-mono" onFocus={(event) => event.currentTarget.select()} />
        <p className="text-sm text-muted-foreground">Save this key now. You can view it only once.</p>
        <div className="flex flex-wrap gap-2">
          <Button type="button" onClick={copyKey}>Copy recovery key</Button>
          <Button type="button" variant="outline" onClick={() => {
            setRecoveryKey(null)
            setStatus({})
          }}>
            I’ve saved the key
          </Button>
        </div>
        <AuthAlerts info={status.info} />
      </div>
    )
  }

  return (
    <form method="post" aria-label={action} onSubmit={generateKey}>
      <fieldset disabled={status.busy} className="grid min-w-0 gap-4">
        <div className="grid gap-1.5">
          <Label htmlFor="key-current-password">Current password</Label>
          <Input id="key-current-password" name="current_password" type="password" autoComplete="current-password" maxLength={200} required />
        </div>
        <AuthAlerts error={status.error} />
        <Button type="submit" variant="outline" className="justify-self-start">
          {status.busy ? 'Generating…' : action}
        </Button>
      </fieldset>
    </form>
  )
}

export default function AccountPage() {
  const { account } = useAuth()
  const location = useLocation()
  const queryClient = useQueryClient()
  const securityKey = ['personal-account-security', account?.user.id] as const
  const security = useQuery({
    queryKey: securityKey,
    queryFn: ({ signal }) => fetchAccountSecurity(signal),
    enabled: Boolean(account?.user),
  })
  if (!account?.user) return null
  const capabilities = security.isError ? undefined : security.data
  const profileEditing = capabilities?.profile_edit_enabled
  function refreshRecoveryKeyStatus(hasKey: boolean) {
    queryClient.setQueryData<AccountSecurity>(securityKey, (current) =>
      current ? { ...current, recovery_key_enabled: hasKey } : current,
    )
    void queryClient.invalidateQueries({ queryKey: securityKey, exact: true })
  }

  return (
    <AppShell>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <PageFrame pageId="personal-account" key={account.user.id + ':' + location.key}>
          <PageHeader title="Account" />
          <AccountSection id="account-profile" title="Profile">
            <ProfileForm key={profileEditing === true ? 'editable' : 'readonly'} user={account.user} security={capabilities} />
            {profileEditing === false && (
              <p className="mt-3 text-sm text-muted-foreground">Your organization manages this Test ID’s profile and password.</p>
            )}
            {profileEditing === true && !capabilities.email_change_enabled && (
              <p className="mt-3 text-sm text-muted-foreground">Email changes are unavailable for this account.</p>
            )}
          </AccountSection>
          {profileEditing === true && (
            <>
              <AccountSection id="account-password" title="Password">
                {capabilities.password_enabled ? <ChangePasswordForm onChanged={() => refreshRecoveryKeyStatus(false)} /> : (
                  <p className="text-sm text-muted-foreground">Password changes are unavailable for this account.</p>
                )}
              </AccountSection>
              <AccountSection id="account-recovery" title="Recovery key"
                description={capabilities.password_enabled
                  ? capabilities.recovery_key_enabled
                    ? 'A recovery key is set. Replacing it makes the previous key unusable.'
                    : 'Save a single-use key to reset your password if you forget it.'
                  : undefined}>
                {capabilities.password_enabled ? (
                  <RecoveryKeyForm keyExists={capabilities.recovery_key_enabled} onIssued={() => refreshRecoveryKeyStatus(true)} />
                ) : (
                  <p className="text-sm text-muted-foreground">Generating a recovery key requires a PDO password.</p>
                )}
              </AccountSection>
            </>
          )}
          {security.isError || (security.isSuccess && typeof profileEditing !== 'boolean') ? (
            <div className="grid justify-items-start gap-2">
              <p role="alert" className="text-sm">Account security settings could not be loaded.</p>
              <Button variant="outline" onClick={() => void security.refetch()}>Retry</Button>
            </div>
          ) : security.isPending && <p role="status" className="text-sm text-muted-foreground">Loading security settings…</p>}
        </PageFrame>
      </div>
    </AppShell>
  )
}
