import { useEffect, useState } from 'react'
import { Navigate, useSearchParams } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { AuthLoading } from '@/components/auth/auth-shell'
import { APP_ROUTES } from '@/lib/app-routes'
import { authRedirectDestination, nextAuthRedirectParam } from '@/lib/auth-redirects'
import { AuthError, exchangeOAuthTicket } from '@/lib/auth-api'

// The completion ticket is single-use. Keep one exchange per ticket across
// effect re-runs (for example React StrictMode double-invoking effects) so the
// browser never sends a second request for the same ticket.
const pendingExchanges = new Map<string, ReturnType<typeof exchangeOAuthTicket>>()

function exchangeTicketOnce(ticket: string) {
  const inFlight = pendingExchanges.get(ticket)
  if (inFlight) return inFlight
  const exchange = exchangeOAuthTicket(ticket)
  pendingExchanges.set(ticket, exchange)
  void exchange
    .catch(() => undefined)
    .finally(() => {
      if (pendingExchanges.get(ticket) === exchange) pendingExchanges.delete(ticket)
    })
  return exchange
}

export default function AuthCompletePage() {
  const [params] = useSearchParams()
  const { establishSession } = useAuth()
  const [error, setError] = useState<string | null>(null)

  const ticket = params.get('ticket')?.trim() ?? ''
  const next = nextAuthRedirectParam(params)

  useEffect(() => {
    if (!ticket) {
      setError('Sign-in could not be completed. Start sign-in again.')
      return
    }

    let active = true

    void (async () => {
      try {
        const session = await exchangeTicketOnce(ticket)
        if (!active) return
        const destination = authRedirectDestination(session, next)
        await establishSession()
        if (!active) return
        // The one-use ticket is exchanged and the cookie session is confirmed.
        // Load the destination as a fresh document so RequireAuth validates the
        // installed cookie with a clean session probe instead of reusing the
        // completion page's in-memory auth state.
        window.location.replace(destination)
      } catch (err) {
        if (!active) return
        if (err instanceof AuthError && err.status === 400) {
          setError('This sign-in link has expired or was already used. Start sign-in again.')
        } else if (err instanceof AuthError) {
          setError(err.message)
        } else {
          setError('Sign-in could not be completed. Please try again.')
        }
      }
    })()

    return () => {
      active = false
    }
  }, [establishSession, next, ticket])

  if (error) {
    return (
      <Navigate
        to={`${APP_ROUTES.login}?auth_error=${encodeURIComponent(error)}`}
        replace
      />
    )
  }

  return <AuthLoading label="Completing sign-in" />
}
