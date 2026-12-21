import { useEffect, useState } from 'react'
import { IconBrandGithub } from '@tabler/icons-react'

import { Button } from '@/components/ui/button'
import type { OAuthProviderCapability } from '@/lib/auth-api'
import { fetchOAuthCapabilities, oauthStartUrl } from '@/lib/auth-api'

const PROVIDER_ICONS: Record<string, typeof IconBrandGithub> = {
  github: IconBrandGithub,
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
}: {
  providers: OAuthProviderCapability[]
  next?: string | null
}) {
  const [pending, setPending] = useState<string | null>(null)

  if (providers.length === 0) return null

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
            onClick={() => {
              setPending(provider.id)
              window.location.assign(
                oauthStartUrl('auth0', next, { connection: provider.connection }),
              )
            }}
          >
            {ProviderIcon ? <ProviderIcon className="size-4" aria-hidden /> : null}
            <span>Continue with {provider.label}</span>
          </Button>
        )
      })}
    </div>
  )
}
