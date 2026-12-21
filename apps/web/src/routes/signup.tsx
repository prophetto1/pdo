import { useState } from 'react'
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AuthAlerts, AuthDivider, AuthFooter, AuthLoading, AuthShell } from '@/components/auth/auth-shell'
import { OAuthButtons, useOAuthProviders } from '@/components/auth/oauth-buttons'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { APP_ROUTES } from '@/lib/app-routes'
import { AuthError, signup } from '@/lib/auth-api'
import { authRedirectDestination, nextAuthRedirectParam } from '@/lib/auth-redirects'

function authPathWithNext(path: string, next: string | null): string {
  return next ? `${path}?${new URLSearchParams({ next })}` : path
}

export default function SignupPage() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const { account, establishSession, isAuthenticated, isSessionChecking } = useAuth()
  const [displayName, setDisplayName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [created, setCreated] = useState(false)
  const oauthProviders = useOAuthProviders()

  const next = nextAuthRedirectParam(params)
  const signInPath = authPathWithNext(APP_ROUTES.login, next)

  if (isSessionChecking) {
    return <AuthLoading label="Checking your session" />
  }

  if (isAuthenticated && account?.user) {
    return <Navigate to={authRedirectDestination(account, next)} replace />
  }

  if (created) {
    return (
      <AuthShell title="Account created" subtitle="Your PDO account is ready.">
        <p role="status" className="text-sm text-muted-foreground">
          Sign in with the email and password you just chose to continue to your Projects.
        </p>
        <Button asChild>
          <Link to={signInPath}>Sign in</Link>
        </Button>
      </AuthShell>
    )
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault()
    if (submitting) return
    setError(null)
    if (password.length < 8) {
      setError('Use a password of at least eight characters.')
      return
    }
    setSubmitting(true)
    try {
      const session = await signup({
        email: email.trim(),
        password,
        displayName: displayName.trim(),
      })
      try {
        await establishSession()
      } catch {
        // The account exists even though the follow-up session check failed.
        setPassword('')
        setCreated(true)
        return
      }
      navigate(authRedirectDestination(session, next), { replace: true })
    } catch (caught) {
      setPassword('')
      if (caught instanceof AuthError && caught.status === 403) {
        setError('Self-service signup is disabled for this PDO deployment. Sign in instead.')
      } else if (caught instanceof AuthError && caught.status === 409) {
        setError('That email is already registered. Sign in instead.')
      } else if (caught instanceof AuthError && caught.status === 422) {
        setError('Enter a valid email address and a password of at least eight characters.')
      } else if (caught instanceof AuthError && caught.status === 429) {
        setError('Too many attempts. Wait a moment and try again.')
      } else {
        setError('Account creation is unavailable. Please try again.')
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <AuthShell
      title="Create your PDO account"
      subtitle="Start with your own workspace and Projects list."
    >
      <AuthAlerts error={error} />
      {oauthProviders.length > 0 ? (
        <>
          <OAuthButtons providers={oauthProviders} next={next} />
          <AuthDivider label="or" />
        </>
      ) : null}
      <form onSubmit={handleSubmit} className="grid gap-4">
        <div className="grid gap-1.5">
          <Label htmlFor="signup-display-name">Display name (optional)</Label>
          <Input
            id="signup-display-name"
            name="display_name"
            autoComplete="name"
            maxLength={200}
            value={displayName}
            onChange={(event) => setDisplayName(event.target.value)}
          />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="signup-email">Email</Label>
          <Input
            id="signup-email"
            name="email"
            type="email"
            autoComplete="email"
            maxLength={320}
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="signup-password">Password</Label>
          <Input
            id="signup-password"
            name="password"
            type="password"
            autoComplete="new-password"
            minLength={8}
            maxLength={200}
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
          <p className="text-xs text-muted-foreground">At least eight characters.</p>
        </div>
        <Button type="submit" disabled={submitting}>
          {submitting ? 'Creating account…' : 'Create account'}
        </Button>
      </form>
      <AuthFooter prompt="Already have an account?" linkTo={signInPath} linkLabel="Sign in" />
    </AuthShell>
  )
}
