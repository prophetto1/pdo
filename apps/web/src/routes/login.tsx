import { useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AuthAlerts, AuthDivider, AuthFooter, AuthLoading, AuthShell } from '@/components/auth/auth-shell'
import { OAuthButtons, useOAuthProviders } from '@/components/auth/oauth-buttons'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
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
      <AuthShell title="You're signed in" subtitle={`Signed in as ${account.user.email}.`}>
        <AuthAlerts error={error} info={info} />
        <Button type="button" onClick={() => navigate(continueDestination, { replace: true })}>
          Continue
        </Button>
        <Button
          type="button"
          variant="outline"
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
        </Button>
      </AuthShell>
    )
  }

  if (setupRequired === null) {
    if (!error) {
      return <AuthLoading label="Checking owner setup" />
    }

    return (
      <AuthShell title="Sign in" subtitle="Owner access could not be checked.">
        <AuthAlerts error={error} />
        <Button type="button" onClick={() => setStatusAttempt((attempt) => attempt + 1)}>
          Retry
        </Button>
      </AuthShell>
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

  return (
    <AuthShell
      title={hostedGrant ? 'Activate your PDO account' : setupRequired ? 'Set up owner account' : 'Welcome back'}
      subtitle={
        hostedGrant
          ? 'Enter your email and choose a new PDO password.'
          : setupRequired
          ? 'Create the credentials for this local PDO installation.'
          : 'Sign in to continue to PDO.'
      }
    >
      <AuthAlerts error={displayedError} info={info} />
      {!choosingPassword && oauthProviders.length > 0 ? (
        <>
          <OAuthButtons providers={oauthProviders} next={next} />
          <AuthDivider label="or" />
        </>
      ) : null}
      <form onSubmit={handleSubmit} className="grid gap-4">
        {setupRequired ? (
          <div className="grid gap-1.5">
            <Label htmlFor="owner-display-name">Display name (optional)</Label>
            <Input
              id="owner-display-name"
              autoComplete="name"
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
            />
          </div>
        ) : null}
        <div className="grid gap-1.5">
          <Label htmlFor="owner-email">Email</Label>
          <Input
            id="owner-email"
            type="email"
            autoComplete="email"
            required
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="owner-password">{hostedGrant ? 'Choose a new PDO password' : 'Password'}</Label>
          <Input
            id="owner-password"
            type="password"
            autoComplete={choosingPassword ? 'new-password' : 'current-password'}
            minLength={choosingPassword ? 8 : undefined}
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
        </div>
        {hostedGrant && (
          <div className="grid gap-1.5">
            <Label htmlFor="owner-password-confirmation">Confirm new password</Label>
            <Input
              id="owner-password-confirmation"
              type="password"
              autoComplete="new-password"
              required
              value={confirmation}
              onChange={(event) => setConfirmation(event.target.value)}
            />
          </div>
        )}
        <Button type="submit" disabled={submitting}>
          {submitting
            ? choosingPassword
              ? 'Setting up…'
              : 'Signing in…'
            : hostedGrant ? 'Activate and sign in' : setupRequired
              ? 'Set up owner'
              : 'Sign in'}
        </Button>
      </form>
      {!choosingPassword && (
        <Link className="justify-self-center text-sm underline underline-offset-4" to={APP_ROUTES.recoverPassword}>
          Forgot password?
        </Link>
      )}
      {!choosingPassword && (
        <AuthFooter prompt="New to PDO?" linkTo={signupPath} linkLabel="Create an account" />
      )}
      {hostedGrant && (
        <Button type="button" variant="outline" disabled={submitting} onClick={() => {
          clearHostedOwnerActivation()
          setPassword('')
          setConfirmation('')
          setError(null)
        }}>
          Use password sign-in
        </Button>
      )}
    </AuthShell>
  )
}
