// Adapted from OpenAgents Workspace agent-setup-auth-choice.tsx (Apache-2.0).
import { useId, type ComponentType } from 'react'
import { KeyRound, LogIn, Timer } from 'lucide-react'

import { Field, FieldContent, FieldDescription, FieldLabel, FieldTitle } from '@/components/ui/field'
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group'
import { cn } from '@/lib/cn'

export type AuthChoice = 'subscription' | 'key' | 'later'

export function AgentSetupAuthChoice({ value, allowed, onChange }: {
  value: AuthChoice | null
  allowed: AuthChoice
  onChange: (value: AuthChoice) => void
}) {
  const idPrefix = useId()
  const options: { id: AuthChoice; icon: ComponentType<{ className?: string }>; title: string; description: string }[] = [
    { id: 'subscription', icon: LogIn, title: 'Sign in with an account',
      description: allowed === 'subscription' ? 'Use the Codex account on this computer.' : 'This runtime uses a verified organization API key.' },
    { id: 'key', icon: KeyRound, title: 'Use an API key',
      description: allowed === 'key' ? 'Choose or verify a Z.AI Standard connection for this organization.' : 'This Codex setup uses its native account.' },
    { id: 'later', icon: Timer, title: 'Connect later', description: 'Complete the account connection before creating a project agent.' },
  ]

  return (
    <RadioGroup aria-label="Authentication" value={value ?? ''}
      onValueChange={next => { if (next === allowed) onChange(allowed) }}>
      {options.map(({ id, icon: Icon, title, description }) => (
        <FieldLabel key={id} htmlFor={idPrefix + id}
          className={cn('w-full', id === allowed ? 'cursor-pointer' : 'opacity-70')}>
          <Field orientation="horizontal" className={cn('gap-3', id === value && 'border-primary bg-primary/5')}>
            <Icon className="size-5 shrink-0 text-muted-foreground" />
            <FieldContent><FieldTitle>{title}</FieldTitle><FieldDescription>{description}</FieldDescription></FieldContent>
            <RadioGroupItem value={id} id={idPrefix + id} data-testid={'agent-setup-auth-' + id} disabled={id !== allowed} />
          </Field>
        </FieldLabel>
      ))}
    </RadioGroup>
  )
}
