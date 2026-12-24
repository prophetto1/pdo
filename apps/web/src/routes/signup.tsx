import { useState } from 'react'
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AuthLoading } from '@/components/auth/auth-shell'
import { OAuthButtons, useOAuthProviders } from '@/components/auth/oauth-buttons'
import { PublicAuthAlerts, PublicAuthShell } from '@/components/auth/public-auth-shell'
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
      <PublicAuthShell
        headline={
          <>
            <span className="pdo-login-line">Account</span>{' '}
            <span className="pdo-login-line">
              <mark className="pdo-landing-markword">created.</mark>
            </span>
          </>
        }
        subtitle="Your account is ready."
      >
        <p role="status" className="pdo-login-status">
          Sign in with the email and password you just chose to continue to your Projects.
        </p>
        <Link className="pdo-login-btn" to={signInPath}>
          Sign in
        </Link>
      </PublicAuthShell>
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
        setError('Self-service signup is disabled for this deployment. Sign in instead.')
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
    <PublicAuthShell
      headline={
        <>
          <span className="pdo-login-line">Create your</span>{' '}
          <span className="pdo-login-line">
            <mark className="pdo-landing-markword">account.</mark>
          </span>
        </>
      }
      subtitle="Start with your own workspace and Projects list."
    >
      <PublicAuthAlerts error={error} />
      {oauthProviders.length > 0 ? (
        <>
          <OAuthButtons providers={oauthProviders} next={next} appearance="tiles" />
          <p className="pdo-login-or">or sign up with email</p>
        </>
      ) : null}
      <form onSubmit={handleSubmit} className="pdo-login-form">
        <div className="pdo-login-field">
          <label className="pdo-login-label" htmlFor="signup-display-name">
            Display name (optional)
          </label>
          <input
            className="pdo-login-input"
            id="signup-display-name"
            name="display_name"
            autoComplete="name"
            maxLength={200}
            value={displayName}
            onChange={(event) => setDisplayName(event.target.value)}
          />
        </div>
        <div className="pdo-login-field">
          <label className="pdo-login-label" htmlFor="signup-email">
            Email
          </label>
          <input
            className="pdo-login-input"
            id="signup-email"
            name="email"
            type="email"
            autoComplete="email"
            maxLength={320}
            placeholder="you@example.com"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </div>
        <div className="pdo-login-field">
          <label className="pdo-login-label" htmlFor="signup-password">
            Password
          </label>
          <input
            className="pdo-login-input"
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
          <p className="pdo-login-hint">At least eight characters.</p>
        </div>
        <button type="submit" className="pdo-login-btn" disabled={submitting}>
          {submitting ? 'Creating account…' : 'Create account'}
        </button>
      </form>
      <p className="pdo-login-switch">
        Already have an account?{' '}
        <Link className="pdo-login-switch-link" to={signInPath}>
          Sign in
        </Link>
      </p>
    </PublicAuthShell>
  )
}
