import { useEffect, useState } from 'react'
import { IconBrandGithub, IconBrandGoogle } from '@tabler/icons-react'

import { Button } from '@/components/ui/button'
import type { OAuthProviderCapability } from '@/lib/auth-api'
import { fetchOAuthCapabilities, oauthStartUrl } from '@/lib/auth-api'

const PROVIDER_ICONS: Record<string, typeof IconBrandGithub> = {
  github: IconBrandGithub,
  google: IconBrandGoogle,
}

/**
 * Reads the server's public OAuth capability. Fails closed: while loading, on
 * any error, or when the deployment returns no providers, nothing is rendered.
 */
export function useOAuthProviders(): OAuthProviderCapability[] {
  const [providers, setProviders] = useState<OAuthProviderCapability[]>([])

  useEffect(() => {
    let active = true
    fetchOAuthCapabilities()
      .then((capabilities) => {
        if (active) setProviders(capabilities.providers)
      })
      .catch(() => {
        if (active) setProviders([])
      })
    return () => {
      active = false
    }
  }, [])

  return providers
}

export function OAuthButtons({
  providers,
  next,
  appearance = 'stacked',
}: {
  providers: OAuthProviderCapability[]
  next?: string | null
  appearance?: 'stacked' | 'tiles'
}) {
  const [pending, setPending] = useState<string | null>(null)

  if (providers.length === 0) return null

  const start = (provider: OAuthProviderCapability) => {
    setPending(provider.id)
    window.location.assign(oauthStartUrl('auth0', next, { connection: provider.connection }))
  }

  if (appearance === 'tiles') {
    const single = providers.length === 1
    return (
      <div className="pdo-login-oauth" role="group" aria-label="Continue with a provider">
        {single ? null : <p className="pdo-login-oauth-k">Continue with</p>}
        <div className={single ? 'pdo-login-oauth-row pdo-login-oauth-row-single' : 'pdo-login-oauth-row'}>
          {providers.map((provider) => {
            const ProviderIcon = PROVIDER_ICONS[provider.id]
            const fullLabel = `Continue with ${provider.label}`
            return (
              <button
                key={provider.id}
                type="button"
                className="pdo-login-oauth-btn"
                disabled={pending !== null}
                aria-busy={pending === provider.id || undefined}
                aria-label={fullLabel}
                onClick={() => start(provider)}
              >
                {ProviderIcon ? <ProviderIcon className="size-4" aria-hidden /> : null}
                <span>{single ? fullLabel : provider.label}</span>
              </button>
            )
          })}
        </div>
      </div>
    )
  }

  return (
    <div className="grid gap-2">
      {providers.map((provider) => {
        const ProviderIcon = PROVIDER_ICONS[provider.id]
        return (
          <Button
            key={provider.id}
            type="button"
            variant="outline"
            className="w-full justify-center gap-2"
            disabled={pending !== null}
            aria-busy={pending === provider.id || undefined}
            onClick={() => start(provider)}
          >
            {ProviderIcon ? <ProviderIcon className="size-4" aria-hidden /> : null}
            <span>Continue with {provider.label}</span>
          </Button>
        )
      })}
    </div>
  )
}
