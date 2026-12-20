import { ArrowRight } from 'lucide-react'
import { Link, Navigate } from 'react-router'

import { useAuth } from '@/components/auth/AuthProvider'
import { Button } from '@/components/ui/button'
import { APP_ROUTES } from '@/lib/app-routes'
import { authRedirectDestination } from '@/lib/auth-redirects'

export default function LandingPage() {
  const { account, isAuthenticated } = useAuth()

  if (isAuthenticated && account) {
    return <Navigate to={authRedirectDestination(account)} replace />
  }

  return (
    <main className="min-h-svh bg-background px-6 text-foreground sm:px-10 lg:px-16">
      <div className="mx-auto flex min-h-svh w-full max-w-6xl flex-col">
        <header className="flex items-center gap-2.5 border-b border-border py-5 sm:py-7">
          <img src="/favicon.svg" alt="" width="32" height="32" />
          <span className="text-lg font-semibold tracking-tight">PDO</span>
        </header>

        <div className="grid flex-1 content-center items-center gap-10 py-10 sm:py-14 lg:grid-cols-[1.1fr_1fr] lg:gap-16">
          <section aria-labelledby="landing-title">
            <h1
              id="landing-title"
              className="max-w-[12ch] text-[clamp(2.5rem,6.3vw,5.75rem)] leading-[0.99] font-semibold tracking-[-0.055em] text-balance"
            >
              Product Development Operations
            </h1>
            <p className="mt-6 max-w-sm text-base leading-relaxed text-muted-foreground sm:text-lg">
              A workspace for your project conversations, files, and agents.
            </p>
            <div className="mt-7 flex flex-wrap items-center gap-3">
              <Button asChild size="lg" className="min-h-11 gap-3 px-6">
                <Link to={APP_ROUTES.login}>
                  Log in <ArrowRight aria-hidden="true" />
                </Link>
              </Button>
              <Button asChild size="lg" variant="outline" className="min-h-11 px-6">
                <Link to={APP_ROUTES.signup}>Create account</Link>
              </Button>
            </div>
          </section>

          <div
            aria-hidden="true"
            className="relative isolate grid h-36 place-items-center overflow-hidden rounded-2xl bg-[#111827] sm:h-52 lg:h-auto lg:aspect-[5/4]"
          >
            <div className="absolute inset-0 bg-[linear-gradient(#8bd5ca14_1px,transparent_1px),linear-gradient(90deg,#8bd5ca14_1px,transparent_1px)] bg-size-[2rem_2rem] bg-center" />
            <div className="absolute aspect-square w-[82%] rounded-full border border-[#8bd5ca40]" />
            <div className="absolute aspect-square w-[58%] rounded-full border border-[#8bd5ca55]" />
            <div className="absolute aspect-square w-[35%] rounded-full border border-[#8bd5ca70]" />
            <img src="/favicon.svg" alt="" width="88" height="88" className="relative w-16 sm:w-20 lg:w-24" />
          </div>
        </div>
      </div>
    </main>
  )
}
