import { useState, type FormEvent } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'

import { AuthAlerts, AuthShell } from '@/components/auth/auth-shell'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { APP_ROUTES } from '@/lib/app-routes'
import { accountRequestError, resetAccountPassword } from '@/lib/personal-account-api'
import { QUERY_KEYS } from '@/lib/query-policy'

export default function RecoverPasswordPage() {
  const queryClient = useQueryClient()
  const [submitting, setSubmitting] = useState(false)
  const [complete, setComplete] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function resetPassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (submitting) return
    const form = event.currentTarget
    const fields = new FormData(form)
    const newPassword = String(fields.get('new_password') ?? '')
    if (newPassword !== fields.get('confirm_password')) {
      setError('The new passwords do not match.')
      return
    }
    setError(null)
    setSubmitting(true)
    try {
      await resetAccountPassword(
        String(fields.get('email') ?? '').trim(),
        String(fields.get('recovery_key') ?? '').trim(),
        newPassword,
      )
      form.reset()
      setComplete(true)
      void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.user.account, exact: true })
    } catch (caught) {
      setError(accountRequestError(caught, 'Check your email and recovery key, then try again.'))
    } finally {
      setSubmitting(false)
    }
  }

  if (complete) {
    return (
      <AuthShell title="Password reset">
        <p role="status" className="text-sm text-muted-foreground">
          Your recovery key has been used and all sessions for this account have been signed out.
        </p>
        <Button asChild><a href={APP_ROUTES.login}>Sign in</a></Button>
      </AuthShell>
    )
  }

  return (
    <AuthShell title="Reset password" subtitle="Enter your email and the recovery key you saved from your account.">
      <form method="post" aria-label="Reset password" onSubmit={resetPassword}>
        <fieldset disabled={submitting} className="grid min-w-0 gap-4">
          <div className="grid gap-1.5">
            <Label htmlFor="recover-email">Email</Label>
            <Input id="recover-email" name="email" type="email" autoComplete="email" maxLength={320} required />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="recover-key">Recovery key</Label>
            <Input id="recover-key" name="recovery_key" type="password" autoComplete="off"
              autoCapitalize="none" spellCheck={false} maxLength={120} required />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="recover-new-password">New password</Label>
            <Input id="recover-new-password" name="new_password" type="password" autoComplete="new-password" minLength={8} maxLength={200} required />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="recover-confirm-password">Confirm new password</Label>
            <Input id="recover-confirm-password" name="confirm_password" type="password" autoComplete="new-password" maxLength={200} required />
          </div>
          <AuthAlerts error={error} />
          <Button type="submit">{submitting ? 'Resetting…' : 'Reset password'}</Button>
        </fieldset>
      </form>
      <Link className="justify-self-center text-sm underline underline-offset-4" to={APP_ROUTES.login}>
        Back to sign in
      </Link>
    </AuthShell>
  )
}
