import { useLayoutEffect, useRef, useState } from 'react'
import { Link, Navigate } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { APP_ROUTES } from '@/lib/app-routes'
import { authRedirectDestination } from '@/lib/auth-redirects'
import { LandingMarquee } from './landing-marquee'
import './landing.css'

const BEATS = [
  {
    n: '01',
    title: 'In the thread.',
    body: 'People and agents decide what gets done, and who does it.',
  },
  {
    n: '02',
    title: 'In the project files.',
    body: 'The brief, the sources, and the work in progress.',
  },
  {
    n: '03',
    title: 'In review.',
    body: 'What the agent did, what changed, and who picks up the next step.',
  },
]

function BroadsheetLanding() {
  return (
    <main className="pdo-landing">
      <div className="pdo-landing-inner">
        <header className="pdo-landing-nav">
          <span className="pdo-landing-brand">
            <img className="pdo-landing-mark" src="/favicon.svg" alt="" width={28} height={28} />
          </span>
          <Link className="pdo-landing-login" to={APP_ROUTES.login}>
            Log in
          </Link>
        </header>

        <div className="pdo-landing-body">
          <section aria-labelledby="landing-title" className="pdo-landing-copy">
            <h1 id="landing-title" className="pdo-landing-display">
              <span className="pdo-landing-line">Your project can</span>{' '}
              <span className="pdo-landing-line">
                have <mark className="pdo-landing-markword">agents</mark>
              </span>{' '}
              <span className="pdo-landing-line">on its team.</span>
            </h1>
            <p className="pdo-landing-sub">
              Named agents with their own memory and their own job work your project’s threads and
              files alongside the people on it, with every step on the record.
            </p>
            <div className="pdo-landing-cta">
              <Link className="pdo-landing-button" to={APP_ROUTES.signup}>
                Create account
              </Link>
            </div>
          </section>

          <aside className="pdo-landing-aside" aria-label="What happens in a project">
            {BEATS.map((beat) => (
              <div key={beat.n} className="pdo-landing-beat">
                <span className="pdo-landing-n">{beat.n}</span>
                <h2 className="pdo-landing-beat-title">{beat.title}</h2>
                <p className="pdo-landing-beat-body">{beat.body}</p>
              </div>
            ))}
          </aside>
        </div>

        <div className="pdo-landing-slotwrap">
          <div
            className="pdo-landing-slot"
            role="img"
            aria-label="Reserved space for a capture of the real workspace"
          >
            <svg
              className="pdo-landing-slot-icon"
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.6"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <rect x="3" y="4" width="18" height="14" rx="2" />
              <path d="M3 15l5-4 4 3 3-2 6 4" />
              <circle cx="9" cy="9" r="1.2" />
            </svg>
            <span className="pdo-landing-slot-k">Product visual — reserved</span>
            <span className="pdo-landing-slot-t">
              A capture of the real workspace goes here once its pages are settled.
            </span>
          </div>
        </div>
      </div>
    </main>
  )
}

type LandingVariant = 'broadsheet' | 'marquee'

const LANDING_NEXT_KEY = 'pdo-landing-next'

/**
 * For now the public landing alternates on every visit: first visit shows
 * The Broadsheet, the next The Marquee, then back again. The stored value is
 * the variant the next visit should show; a fresh browser defaults to The
 * Broadsheet (the chosen design).
 */
function useAlternatingLandingVariant(): LandingVariant {
  const [variant, setVariant] = useState<LandingVariant>('broadsheet')
  const chosen = useRef(false)

  useLayoutEffect(() => {
    if (chosen.current) return
    chosen.current = true
    try {
      const next: LandingVariant =
        window.localStorage.getItem(LANDING_NEXT_KEY) === 'marquee' ? 'marquee' : 'broadsheet'
      window.localStorage.setItem(LANDING_NEXT_KEY, next === 'marquee' ? 'broadsheet' : 'marquee')
      setVariant(next)
    } catch {
      setVariant('broadsheet')
    }
  }, [])

  return variant
}

export default function LandingPage() {
  const { account, isAuthenticated } = useAuth()
  const variant = useAlternatingLandingVariant()

  if (isAuthenticated && account) {
    return <Navigate to={authRedirectDestination(account)} replace />
  }

  return variant === 'marquee' ? <LandingMarquee /> : <BroadsheetLanding />
}
