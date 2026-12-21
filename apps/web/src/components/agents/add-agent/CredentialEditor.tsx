import { useState, type FormEvent } from 'react'
import { KeyRound } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { InputGroup, InputGroupInput } from '@/components/ui/input-group'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useReplaceProviderCredential, useRevokeProviderCredential } from '@/hooks/use-provider-connections'
import type { ProviderConnectionDetail } from '@/lib/organization-ai-api'
import { notify } from '@/lib/notify'
import { errorMessage } from '@/lib/pdo-api'

export function CredentialEditor({
  connection,
  organizationPublicId,
  allowRevoke = true,
  onSaved,
}: {
  connection: ProviderConnectionDetail
  organizationPublicId: string
  allowRevoke?: boolean
  onSaved?: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [fields, setFields] = useState<Record<string, string>>({})
  const replaceCredential = useReplaceProviderCredential(organizationPublicId)
  const revokeCredential = useRevokeProviderCredential(organizationPublicId)
  const schema = connection.credential_schema

  if (!schema) return null
  const credentialSchema = schema

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (onSaved) setFields({})
    try {
      await replaceCredential.mutateAsync({
        publicId: connection.public_id,
        input: {
          credential_schema_id: credentialSchema.schema_id,
          credential_schema_version: credentialSchema.version,
          expected_version: connection.version,
          fields,
        },
      })
      setFields({})
      setEditing(false)
      onSaved?.()
      notify.success('Credential saved. Secret values were cleared from the browser.')
    } catch (error) {
      notify.error(errorMessage(error))
    }
  }

  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => setEditing((value) => !value)} size="sm" type="button" variant="outline">
          <KeyRound aria-hidden="true" />
          {connection.secret_present ? 'Replace credential' : 'Add credential'}
        </Button>
        {connection.secret_present && allowRevoke ? (
          <Button
            disabled={revokeCredential.isPending}
            onClick={async () => {
              try {
                await revokeCredential.mutateAsync({
                  expectedVersion: connection.version,
                  publicId: connection.public_id,
                })
                notify.success('Credential revoked.')
              } catch (error) {
                notify.error(errorMessage(error))
              }
            }}
            size="sm"
            type="button"
            variant="ghost"
          >
            Revoke
          </Button>
        ) : null}
      </div>

      {editing ? (
        <form className="grid gap-4 rounded-md bg-muted/45 p-4" onSubmit={submit}>
          <div>
            <p className="text-sm font-medium">Write-only credential</p>
            <p className="mt-1 text-xs leading-5 text-muted-foreground">
              PDO never returns stored secret values to this form.
            </p>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            {schema.fields.map((field) => (
              <Field key={field.field_id}>
                <FieldLabel htmlFor={`${connection.public_id}-${field.field_id}`}>
                  {field.label}
                </FieldLabel>
                {field.input_kind === 'select' ? (
                  <Select
                    onValueChange={(value) => setFields((current) => ({
                      ...current,
                      [field.field_id]: value,
                    }))}
                    value={fields[field.field_id] ?? ''}
                  >
                    <SelectTrigger className="w-full" id={`${connection.public_id}-${field.field_id}`}>
                      <SelectValue placeholder="Select" />
                    </SelectTrigger>
                    <SelectContent>
                      {(field.allowed_values ?? []).map((value) => (
                        <SelectItem key={value} value={value}>{value}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                ) : (
                  <InputGroup>
                    <InputGroupInput
                      autoComplete="new-password"
                      id={`${connection.public_id}-${field.field_id}`}
                      onChange={(event) => {
                        const value = event.currentTarget.value
                        setFields((current) => ({ ...current, [field.field_id]: value }))
                      }}
                      required={field.required}
                      type={field.input_kind === 'secret' ? 'password' : field.input_kind === 'number' ? 'number' : 'text'}
                      value={fields[field.field_id] ?? ''}
                    />
                  </InputGroup>
                )}
                {field.help ? <FieldDescription>{field.help}</FieldDescription> : null}
              </Field>
            ))}
          </div>
          <div className="flex justify-end gap-2">
            <Button
              onClick={() => {
                setEditing(false)
                setFields({})
              }}
              type="button"
              variant="ghost"
            >
              Cancel
            </Button>
            <Button disabled={replaceCredential.isPending} type="submit">
              {replaceCredential.isPending ? 'Saving…' : 'Save credential'}
            </Button>
          </div>
        </form>
      ) : null}
    </div>
  )
}
