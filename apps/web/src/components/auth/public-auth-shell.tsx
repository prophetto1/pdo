import type { ReactNode } from 'react'

import '../../routes/landing.css'
import '../../routes/login.css'

/**
 * Minimal public auth door shared by sign-in and sign-up: no top bar, no rules,
 * just the display heading, one subtitle line and the form stack on the
 * landing's paper Day / dark Night tokens.
 */
export function PublicAuthShell({
  headline,
  subtitle,
  children,
}: {
  headline: ReactNode
  subtitle: string
  children: ReactNode
}) {
  return (
    <main className="pdo-landing pdo-login">
      <div className="pdo-login-panel">
        <h1 className="pdo-login-display">{headline}</h1>
        <p className="pdo-login-sub">{subtitle}</p>
        <div className="pdo-login-stack">{children}</div>
      </div>
    </main>
  )
}

export function PublicAuthAlerts({ error, info }: { error?: string | null; info?: string | null }) {
  if (!error && !info) return null
  return (
    <div className="pdo-login-alerts" role="alert">
      {error ? <p className="pdo-login-alert">{error}</p> : null}
      {info ? <p className="pdo-login-alert pdo-login-alert-info">{info}</p> : null}
    </div>
  )
}
