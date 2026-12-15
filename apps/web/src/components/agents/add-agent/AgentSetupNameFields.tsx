// Adapted from OpenAgents Workspace agent-setup-name-fields.tsx (Apache-2.0).
import { useId } from 'react'
import { Field, FieldDescription, FieldError, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'

export type SetupName = { label: string; name: string }

export function AgentNameField({ value, invalid, collision, onLabel, onName }: {
  value: SetupName
  invalid: boolean
  collision: boolean
  onLabel: (value: string) => void
  onName: (value: string) => void
}) {
  const labelId = useId()
  const nameId = useId()
  const errorId = useId()
  return <div className="grid gap-5">
    <Field>
      <FieldLabel htmlFor={labelId}>Agent name</FieldLabel>
      <Input id={labelId} required value={value.label} autoComplete="off" maxLength={200}
        data-testid="agent-setup-name" onChange={event => onLabel(event.target.value)}
        placeholder="Researcher" className="h-10" />
      <FieldDescription>Your team sees this name in the project roster and conversations.</FieldDescription>
    </Field>
    <Field data-invalid={invalid || collision || undefined}>
      <FieldLabel htmlFor={nameId}>Handle</FieldLabel>
      <Input id={nameId} required value={value.name} autoComplete="off" spellCheck={false} maxLength={63}
        aria-invalid={invalid || collision || undefined}
        aria-describedby={invalid || collision ? errorId : undefined}
        onChange={event => onName(event.target.value)} className="h-10 font-mono" />
      {invalid || collision ? <FieldError id={errorId} data-testid="agent-setup-name-error">
        {collision ? 'This project already has an agent with that handle.'
          : 'Start with a lowercase letter. Use lowercase letters, numbers, hyphens, and underscores.'}
      </FieldError> : <FieldDescription>A unique handle in this project.</FieldDescription>}
    </Field>
  </div>
}
