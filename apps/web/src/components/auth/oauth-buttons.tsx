import { useState } from 'react'
import type { Icon } from '@tabler/icons-react'
import { IconBrandGithub, IconBrandGoogle, IconBrandWindows, IconMail } from '@tabler/icons-react'

import { Button } from '@/components/ui/button'
import type { Auth0Connection } from '@/lib/auth-api'
import { oauthStartUrl } from '@/lib/auth-api'

type Auth0LoginChoice = {
  id: string
  label: string
  connection?: Auth0Connection
  icon: Icon
}

const AUTH0_LOGIN_CHOICES: Auth0LoginChoice[] = [
  {
    id: 'google',
    label: 'Continue with Google',
    connection: 'google-oauth2',
    icon: IconBrandGoogle,
  },
  {
    id: 'github',
    label: 'Continue with GitHub',
    connection: 'github',
    icon: IconBrandGithub,
  },
  {
    id: 'microsoft',
    label: 'Continue with Microsoft',
    connection: 'windowslive',
    icon: IconBrandWindows,
  },
  {
    id: 'email',
    label: 'Continue with email',
    icon: IconMail,
  },
]

export function OAuthButtons({ next }: { next?: string | null }) {
  const [pending, setPending] = useState<string | null>(null)

  return (
    <div className="grid gap-2">
      {AUTH0_LOGIN_CHOICES.map((choice) => {
        const ChoiceIcon = choice.icon
        return (
          <Button
            key={choice.id}
            type="button"
            variant="outline"
            className="w-full justify-center gap-2"
            disabled={pending !== null}
            aria-busy={pending === choice.id || undefined}
            onClick={() => {
              setPending(choice.id)
              window.location.assign(
                oauthStartUrl('auth0', next, { connection: choice.connection ?? null }),
              )
            }}
          >
            <ChoiceIcon className="size-4" aria-hidden />
            <span>{choice.label}</span>
          </Button>
        )
      })}
    </div>
  )
}
