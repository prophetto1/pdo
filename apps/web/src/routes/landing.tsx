import { Link, Navigate } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { APP_ROUTES } from '@/lib/app-routes'
import { authRedirectDestination } from '@/lib/auth-redirects'
import './landing.css'

const STEPS: readonly { n: string; title: string; body: string }[] = [
  { n: '01', title: 'Save a setup.', body: 'Organization AI keeps the model and harness together.' },
  { n: '02', title: 'Define the agent.', body: 'Name, role, resources, and memory stay with that agent.' },
  { n: '03', title: 'Get the reply.', body: 'Run locally, then send from the original thread.' },
]

function OpeningLanding() {
  return (
    <main className="pdo-landing pdo-landing-opening">
      <div className="pdo-landing-inner">
        <header className="pdo-landing-nav">
          <a className="pdo-landing-brand" href="#landing-title">
            <img className="pdo-landing-mark" src="/favicon.svg" alt="" width={28} height={28} />
            <span className="pdo-landing-wordmark">kaiAI</span>
          </a>
          <Link className="pdo-landing-login" to={APP_ROUTES.login}>
            Log in
          </Link>
        </header>

        <section className="pdo-landing-hero">
          <div>
            <h1 id="landing-title" className="pdo-landing-display">
              <span className="pdo-landing-line">Your project can</span>{' '}
              <span className="pdo-landing-line">
                have{' '}
                <span className="pdo-landing-markword">agents</span>
              </span>{' '}
              <span className="pdo-landing-line">on its team.</span>
            </h1>
            <p className="pdo-landing-sub">
              Named agents with their own memory and their own job work your project’s threads and
              files alongside the people on it, with every step on the record.
            </p>
            <p className="pdo-landing-caption">
              Save a setup, define the agent, then get the reply in the original thread.
            </p>
            <div className="pdo-landing-cta">
              <Link className="pdo-landing-button" to={APP_ROUTES.signup}>
                Create account
              </Link>
            </div>
          </div>
          <div className="pdo-landing-steps">
            {STEPS.map((step) => (
              <div key={step.n} className="pdo-landing-step">
                <span className="pdo-landing-n">{step.n}</span>
                <strong>{step.title}</strong>
                <span>{step.body}</span>
              </div>
            ))}
          </div>
        </section>

        <div className="pdo-landing-close">
          <p>Your project can have agents on its team.</p>
          <Link className="pdo-landing-button" to={APP_ROUTES.signup}>
            Create account
          </Link>
        </div>
      </div>
    </main>
  )
}

export default function LandingPage() {
  const { account, isAuthenticated } = useAuth()

  if (isAuthenticated && account) {
    return <Navigate to={authRedirectDestination(account)} replace />
  }

  return <OpeningLanding />
}
