import { Link } from 'react-router'

import { APP_ROUTES } from '@/lib/app-routes'
import './landing.css'
import './landing-marquee.css'

/**
 * PDO public landing — "The Marquee" (Design #16 v6, candidate E).
 * Shown on / as the alternate to "The Broadsheet" (see landing.tsx).
 */
export function LandingMarquee() {
  return (
    <main className="pdo-landing pdo-marquee">
      <div className="pdo-landing-inner">
        <header className="pdo-landing-nav">
          <span className="pdo-landing-brand">
            <img className="pdo-landing-mark" src="/favicon.svg" alt="" width={28} height={28} />
          </span>
          <Link className="pdo-landing-login" to={APP_ROUTES.login}>
            Log in
          </Link>
        </header>

        <div className="pdo-marquee-hero">
          <div>
            <h1 id="landing-title" className="pdo-marquee-display">
              <span className="pdo-landing-line">Your project can</span>{' '}
              <span className="pdo-landing-line">have agents on</span>{' '}
              <span className="pdo-landing-line">its team.</span>
            </h1>
          </div>
          <div className="pdo-marquee-side">
            <p className="pdo-marquee-sub">
              Named agents with their own memory and their own job work your project’s threads and
              files alongside the people on it, with every step on the record.
            </p>
            <div className="pdo-marquee-cta">
              <Link className="pdo-landing-button" to={APP_ROUTES.signup}>
                Create account
              </Link>
            </div>
          </div>
        </div>

        <div className="pdo-marquee-band">
          <div>
            <p className="pdo-marquee-cap">Inside a project</p>
            <p className="pdo-marquee-ticker">
              <span className="pdo-marquee-line">
                Threads <span className="pdo-marquee-dot">·</span> Project Files{' '}
                <span className="pdo-marquee-dot">·</span>
              </span>
              <span className="pdo-marquee-line">
                Agents <span className="pdo-marquee-dot">·</span> Routines{' '}
                <span className="pdo-marquee-dot">·</span> Issues{' '}
                <span className="pdo-marquee-dot">·</span>
              </span>
              <span className="pdo-marquee-line">
                Tasks <span className="pdo-marquee-dot">·</span> Knowledge{' '}
                <span className="pdo-marquee-dot">·</span> Skills
              </span>
            </p>
          </div>
          <div
            className="pdo-marquee-slot"
            role="img"
            aria-label="Reserved space for a capture of the real workspace"
          >
            <svg
              className="pdo-marquee-slot-icon"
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
            <span className="pdo-marquee-slot-k">Product visual — reserved</span>
            <span className="pdo-marquee-slot-t">
              A capture of the real workspace goes here once its pages are settled.
            </span>
          </div>
        </div>
      </div>
    </main>
  )
}
