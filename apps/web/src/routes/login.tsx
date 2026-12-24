import { useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AuthLoading } from '@/components/auth/auth-shell'
import { OAuthButtons, useOAuthProviders } from '@/components/auth/oauth-buttons'
import { PublicAuthAlerts, PublicAuthShell } from '@/components/auth/public-auth-shell'
import { APP_ROUTES } from '@/lib/app-routes'
import { clearHostedOwnerActivation, pendingHostedOwnerActivation, subscribeHostedOwnerActivation } from '@/lib/hosted-owner-activation'
import { authRedirectDestination, nextAuthRedirectParam } from '@/lib/auth-redirects'
import {
  AuthError,
  fetchLocalOwnerSetupStatus,
  login,
  setupLocalOwner,
  shouldCheckLocalOwnerSetup,
} from '@/lib/auth-api'
import './landing.css'
import './login.css'

export default function LoginPage() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const {
    account,
    clearSession,
    establishSession,
    isAuthenticated,
    isSessionChecking,
  } = useAuth()
  const checkLocalSetup =
    typeof window !== 'undefined' && shouldCheckLocalOwnerSetup(window.location.href)
  const [localSetupRequired, setLocalSetupRequired] = useState<boolean | null>(null)
  const setupRequired = checkLocalSetup ? localSetupRequired : false
  const [statusAttempt, setStatusAttempt] = useState(0)
  const [displayName, setDisplayName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const hostedGrant = useSyncExternalStore(subscribeHostedOwnerActivation, pendingHostedOwnerActivation, () => null)
  const [submitting, setSubmitting] = useState(false)
  const authErrorParam = params.get('auth_error')?.trim() ?? ''
  // OAuth callback failures come from the URL (?auth_error=…) and stay separate
  // from the owner-setup/email-form error so the setup probe cannot clear them.
  const [callbackError, setCallbackError] = useState<string | null>(
    authErrorParam ? authErrorParam.slice(0, 300) : null,
  )
  const [error, setError] = useState<string | null>(null)
  const [info, setInfo] = useState<string | null>(null)
  const choosingPassword = setupRequired || Boolean(hostedGrant)
  const oauthProviders = useOAuthProviders()
  const displayedError = error ?? callbackError

  useEffect(() => {
    setCallbackError(authErrorParam ? authErrorParam.slice(0, 300) : null)
  }, [authErrorParam])

  const next = nextAuthRedirectParam(params)
  const signupPath = next ? `${APP_ROUTES.signup}?${new URLSearchParams({ next })}` : APP_ROUTES.signup
  const continueDestination = useMemo(() => {
    if (!account) return APP_ROUTES.home
    return authRedirectDestination(account, next)
  }, [account, next])

  useEffect(() => {
    if (!checkLocalSetup || isSessionChecking || isAuthenticated) return
    let active = true
    setLocalSetupRequired(null)
    setError(null)
    fetchLocalOwnerSetupStatus()
      .then((status) => {
        if (active) setLocalSetupRequired(status.setup_required)
      })
      .catch((caught) => {
        if (!active) return
        setError(
          caught instanceof AuthError && caught.status === 409
            ? 'Owner setup needs attention before you can sign in.'
            : 'The sign-in service is unavailable. Please try again.',
        )
      })
    return () => {
      active = false
    }
  }, [checkLocalSetup, isAuthenticated, isSessionChecking, statusAttempt])

  useEffect(() => {
    if (isAuthenticated && hostedGrant) {
      clearHostedOwnerActivation()
    }
  }, [hostedGrant, isAuthenticated])

  if (isSessionChecking) {
    return <AuthLoading label="Checking your session" />
  }

  if (isAuthenticated && account?.user) {
    return (
      <PublicAuthShell
        headline={
          <>
            <span className="pdo-login-line">You&#39;re</span>{' '}
            <span className="pdo-login-line">
              <mark className="pdo-landing-markword">signed in.</mark>
            </span>
          </>
        }
        subtitle={`Signed in as ${account.user.email}.`}
      >
        <PublicAuthAlerts error={error} info={info} />
        <button
          type="button"
          className="pdo-login-btn"
          onClick={() => navigate(continueDestination, { replace: true })}
        >
          Continue
        </button>
        <button
          type="button"
          className="pdo-login-btn pdo-login-btn-outline"
          onClick={async () => {
            setError(null)
            try {
              await clearSession()
            } catch {
              setError('Could not end the current session. Please try again.')
            }
          }}
        >
          Log out or switch account
        </button>
      </PublicAuthShell>
    )
  }

  if (setupRequired === null) {
    if (!error) {
      return <AuthLoading label="Checking owner setup" />
    }

    return (
      <PublicAuthShell headline={<span className="pdo-login-line">Sign in.</span>} subtitle="Owner access could not be checked.">
        <PublicAuthAlerts error={error} />
        <button type="button" className="pdo-login-btn" onClick={() => setStatusAttempt((attempt) => attempt + 1)}>
          Retry
        </button>
      </PublicAuthShell>
    )
  }

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault()
    setError(null)
    setCallbackError(null)
    setInfo(null)
    if (hostedGrant && confirmation !== password) {
      setError('The passwords do not match. Enter your new password again.')
      return
    }
    setSubmitting(true)
    try {
      const session = setupRequired
        ? await setupLocalOwner({
            email: email.trim(),
            password,
            displayName: displayName.trim() || undefined,
          })
        : await login({ email: email.trim(), password }, hostedGrant ?? undefined)
      clearHostedOwnerActivation()
      await establishSession()
      navigate(authRedirectDestination(session, next), { replace: true })
    } catch (caught) {
      setPassword('')
      setConfirmation('')
      if (hostedGrant && caught instanceof AuthError && caught.status === 403) {
        clearHostedOwnerActivation()
        setError('This owner setup link is unavailable. Sign in if you already chose a password, or request a new link.')
      } else if (caught instanceof AuthError && caught.status === 401) {
        setError('Invalid email or password.')
      } else if (caught instanceof AuthError && caught.status === 429) {
        setError('Too many sign-in attempts. Wait a moment and try again.')
      } else if (caught instanceof AuthError && caught.status === 409 && setupRequired) {
        setInfo('Owner setup changed. Checking the current sign-in state…')
        setStatusAttempt((attempt) => attempt + 1)
      } else if (hostedGrant) {
        setError('We could not confirm activation. Try signing in with the password you chose, or reopen your setup link.')
      } else {
        setError(
          choosingPassword
            ? 'Owner setup could not be completed. Please try again.'
            : 'Sign in is unavailable. Please try again.',
        )
      }
    } finally {
      setSubmitting(false)
    }
  }

  const headline = hostedGrant ? (
    <>
      <span className="pdo-login-line">Activate your</span>{' '}
      <span className="pdo-login-line">
        <mark className="pdo-landing-markword">account.</mark>
      </span>
    </>
  ) : setupRequired ? (
    <>
      <span className="pdo-login-line">Set up owner</span>{' '}
      <span className="pdo-login-line">
        <mark className="pdo-landing-markword">account.</mark>
      </span>
    </>
  ) : (
    <>
      <span className="pdo-login-line">Welcome</span>{' '}
      <span className="pdo-login-line">
        <mark className="pdo-landing-markword">back.</mark>
      </span>
    </>
  )
  const subtitle = hostedGrant
    ? 'Enter your email and choose a new password.'
    : setupRequired
      ? 'Create the credentials for this local installation.'
      : 'Sign in to continue.'

  return (
    <PublicAuthShell headline={headline} subtitle={subtitle}>
      <PublicAuthAlerts error={displayedError} info={info} />
      {!choosingPassword && oauthProviders.length > 0 ? (
        <>
          <OAuthButtons providers={oauthProviders} next={next} appearance="tiles" />
          <p className="pdo-login-or">or sign in with email</p>
        </>
      ) : null}
      <form onSubmit={handleSubmit} className="pdo-login-form">
        {setupRequired ? (
          <div className="pdo-login-field">
            <label className="pdo-login-label" htmlFor="owner-display-name">
              Display name (optional)
            </label>
            <input
              className="pdo-login-input"
              id="owner-display-name"
              autoComplete="name"
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
            />
          </div>
        ) : null}
        <div className="pdo-login-field">
          <label className="pdo-login-label" htmlFor="owner-email">
            Email
          </label>
          <input
            className="pdo-login-input"
            id="owner-email"
            type="email"
            autoComplete="email"
            placeholder="you@example.com"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </div>
        <div className="pdo-login-field">
          <div className={choosingPassword ? undefined : 'pdo-login-labelrow'}>
            <label className="pdo-login-label" htmlFor="owner-password">
              {hostedGrant ? 'Choose a new password' : 'Password'}
            </label>
            {!choosingPassword ? (
              <Link className="pdo-login-forgot" to={APP_ROUTES.recoverPassword}>
                Forgot password?
              </Link>
            ) : null}
          </div>
          <input
            className="pdo-login-input"
            id="owner-password"
            type="password"
            autoComplete={choosingPassword ? 'new-password' : 'current-password'}
            minLength={choosingPassword ? 8 : undefined}
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
        </div>
        {hostedGrant ? (
          <div className="pdo-login-field">
            <label className="pdo-login-label" htmlFor="owner-password-confirmation">
              Confirm new password
            </label>
            <input
              className="pdo-login-input"
              id="owner-password-confirmation"
              type="password"
              autoComplete="new-password"
              required
              value={confirmation}
              onChange={(event) => setConfirmation(event.target.value)}
            />
          </div>
        ) : null}
        <button type="submit" className="pdo-login-btn" disabled={submitting}>
          {submitting
            ? choosingPassword
              ? 'Setting up…'
              : 'Signing in…'
            : hostedGrant
              ? 'Activate and sign in'
              : setupRequired
                ? 'Set up owner'
                : 'Sign in'}
        </button>
      </form>
      {hostedGrant ? (
        <button
          type="button"
          className="pdo-login-btn pdo-login-btn-outline"
          disabled={submitting}
          onClick={() => {
            clearHostedOwnerActivation()
            setPassword('')
            setConfirmation('')
            setError(null)
          }}
        >
          Use password sign-in
        </button>
      ) : null}
      {!choosingPassword ? (
        <p className="pdo-login-switch">
          New here?{' '}
          <Link className="pdo-login-switch-link" to={signupPath}>
            Create an account
          </Link>
        </p>
      ) : null}
    </PublicAuthShell>
  )
}
