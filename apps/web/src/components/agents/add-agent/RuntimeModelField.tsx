import { useDeferredValue, useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { useAuth } from '@/components/auth/AuthProvider'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { listLlmModels } from '@/lib/organization-ai-api'

export function RuntimeModelField({ organization, provider, value, onChange }: {
  organization: string
  provider: string
  value: string | null
  onChange: (model: string | null) => void
}) {
  const { account } = useAuth()
  const [search, setSearch] = useState('')
  const query = useDeferredValue(search.trim())
  const models = useQuery({
    queryKey: ['runtime-setup-models', organization, account?.user.id, provider, query],
    queryFn: () => listLlmModels(organization, { providerId: provider, limit: 50, query }),
    enabled: Boolean(account?.user.id) && provider !== 'harness-default',
    retry: false,
  })
  const options = (models.data?.items ?? []).filter(model => model.status === 'active' || model.status === 'preview')
  const selectedLabel = options.find(model => model.model_id === value)?.display_name ?? value ?? 'Harness default'

  return <Field>
    <FieldLabel htmlFor="runtime-setup-model">Model</FieldLabel>
    {provider !== 'harness-default' && <Input type="search" aria-label="Find a model"
      placeholder="Find a model" value={search} onChange={event => setSearch(event.target.value)} />}
    <Select value={value ?? ''} onValueChange={model => onChange(model || null)}>
      <SelectTrigger id="runtime-setup-model" className="w-full"><SelectValue>{selectedLabel}</SelectValue></SelectTrigger>
      <SelectContent>
        <SelectItem value="">Harness default</SelectItem>
        {value && !options.some(model => model.model_id === value) && <SelectItem value={value}>{selectedLabel}</SelectItem>}
        {options.map(model => <SelectItem key={model.model_id} value={model.model_id}>{model.display_name}</SelectItem>)}
      </SelectContent>
    </Select>
    {models.isError && <FieldDescription>Model list unavailable. You can use the harness default.</FieldDescription>}
    {provider !== 'harness-default' && models.isFetching && <FieldDescription>Loading models…</FieldDescription>}
    {query && models.isSuccess && options.length === 0 && <FieldDescription>No models match your search.</FieldDescription>}
  </Field>
}
