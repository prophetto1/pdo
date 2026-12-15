// Adapted from OpenAgents CuratedModelField and DeviceModelField, with exact PDO option values.
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { executionReadinessText, type ExecutionOption } from '@/lib/agent-execution-option-state'

function modelLabel(option: ExecutionOption) {
  if (option.kind === 'native') return 'Codex default'
  if (option.binding.variant_id === 'low') return `${option.binding.model} · Low reasoning`
  return option.binding.model
}

export function AgentSetupModelField({ options, selected, onChange, busy }: {
  options: ExecutionOption[]
  selected?: ExecutionOption
  onChange: (optionId: string) => void
  busy: boolean
}) {
  return (
    <Field>
      <FieldLabel htmlFor="agent-setup-model">Model</FieldLabel>
      <Select disabled={busy || options.length === 0} onValueChange={onChange} value={selected?.option_id ?? ''}>
        <SelectTrigger className="h-10 w-full" id="agent-setup-model">
          <SelectValue placeholder={busy ? 'Loading models…' : 'Select model'}>
            {selected && modelLabel(selected)}
          </SelectValue>
        </SelectTrigger>
        <SelectContent>
          {options.map(option => (
            <SelectItem disabled={!option.selectable} key={option.option_id} value={option.option_id}>
              {modelLabel(option)}{option.selectable ? '' : ' · verification required'}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {selected && <FieldDescription>{selected.kind === 'native'
        ? 'Uses the model configured in Codex on this computer.'
        : executionReadinessText(selected)}</FieldDescription>}
    </Field>
  )
}
