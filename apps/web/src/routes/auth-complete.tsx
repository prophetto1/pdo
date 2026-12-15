import { useEffect, useState } from 'react'
import { Navigate, useSearchParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AuthLoading } from '@/components/auth/auth-shell'
import { APP_ROUTES } from '@/lib/app-routes'
import { authRedirectDestination, nextAuthRedirectParam } from '@/lib/auth-redirects'
import { AuthError, exchangeOAuthTicket } from '@/lib/auth-api'

export default function AuthCompletePage() {
  const [params] = useSearchParams()
  const { establishSession } = useAuth()
  const [error, setError] = useState<string | null>(null)
  const [completedDestination, setCompletedDestination] = useState<string | null>(null)

  const ticket = params.get('ticket')?.trim() ?? ''
  const next = nextAuthRedirectParam(params)

  useEffect(() => {
    if (!ticket) {
      setError('Sign-in could not be completed.')
      return
    }

    let cancelled = false

    void (async () => {
      try {
        const session = await exchangeOAuthTicket(ticket)
        if (!cancelled) {
          establishSession()
          setCompletedDestination(authRedirectDestination(session, next))
        }
      } catch (err) {
        if (!cancelled) {
          setError(
            err instanceof AuthError
              ? err.message
              : err instanceof Error
                ? err.message
                : 'Sign-in could not be completed.',
          )
        }
      }
    })()

    return () => {
      cancelled = true
    }
  }, [establishSession, next, ticket])

  if (completedDestination) {
    return <Navigate to={completedDestination} replace />
  }

  if (error) {
    return (
      <Navigate
        to={`${APP_ROUTES.login}?auth_error=${encodeURIComponent(error)}`}
        replace
      />
    )
  }

  return <AuthLoading label="Completing GitHub sign-in" />
}
