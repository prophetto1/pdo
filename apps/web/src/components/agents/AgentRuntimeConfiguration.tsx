import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { useAuth } from '@/components/auth/AuthProvider'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Field, FieldDescription, FieldGroup, FieldLabel } from '@/components/ui/field'
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select'
import { Spinner } from '@/components/ui/spinner'
import { loadAgentExecutionOptions } from '@/lib/agent-capabilities-api'
import { type AgentDefinition, updateAgentRuntimeBinding } from '@/lib/agent-definitions-api'
import { draftExecutionBinding, executionBindingKey, executionOptionRows, executionReadinessText, executionSelectionForSubmit, selectExecutionOption, type ExecutionOptionsRequest, type ExecutionSelectionDraft } from '@/lib/agent-execution-option-state'
import { errorMessage, PdoApiError } from '@/lib/pdo-api'
import { QUERY_KEYS } from '@/lib/query-policy'

type RuntimeProps = { definition: AgentDefinition; organizationPublicId: string; projectPublicId: string }
function draftFromDefinition(definition: AgentDefinition): ExecutionSelectionDraft {
  return { executionOptionId: '', expectedExecutionRevision: '', connectionId: definition.connection_id,
    harnessId: definition.harness_id, model: definition.model, provider: definition.provider, variantId: definition.variant_id ?? '' }
}
export function AgentRuntimeConfiguration(props: RuntimeProps) {
  const { account, isAuthenticated } = useAuth()
  if (!isAuthenticated || !account?.user.id) return null
  const key = JSON.stringify([account.user.id, props.organizationPublicId, props.projectPublicId, props.definition.public_id])
  return <ScopedRuntimeConfiguration key={key} {...props} viewerId={account.user.id} />
}
function ScopedRuntimeConfiguration({ definition, organizationPublicId, projectPublicId, viewerId }: RuntimeProps & { viewerId: string }) {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState(() => draftFromDefinition(definition))
  const active = useRef(false)
  useEffect(() => { active.current = true; return () => { active.current = false } }, [])
  const scope = { viewerId, organizationPublicId, projectPublicId }
  const request: ExecutionOptionsRequest = { purpose: 'rebind', agent_public_id: definition.public_id }
  const options = useQuery({ queryKey: QUERY_KEYS.agentExecutionOptions(scope, request),
    queryFn: ({ signal }) => loadAgentExecutionOptions(scope, request, { signal }), retry: false, staleTime: 0 })
  const rows = executionOptionRows(options.data)
  const selected = rows.find(row => row.option_id === draft.executionOptionId)
  const retained = selected ?? (!draft.executionOptionId ? options.data?.selected_option : undefined)
  const selection = executionSelectionForSubmit(draft, options.data)
  const initial = draftFromDefinition(definition)
  const changed = executionBindingKey(draftExecutionBinding(initial)) !== executionBindingKey(draftExecutionBinding(draft))
  const update = useMutation({
    retry: false,
    mutationFn: async () => {
      const current = executionSelectionForSubmit(draft, options.data)
      if (!current.ok || options.isFetching || options.isError) throw new PdoApiError('Confirm a current execution option before saving.',409)
      return updateAgentRuntimeBinding(organizationPublicId, projectPublicId, definition.public_id,
        { expected_manifest_sha256: definition.manifest_sha256, ...current.binding })
    },
    onSuccess: async () => {
      if (!active.current) return
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: QUERY_KEYS.agentDefinitions.list(organizationPublicId, projectPublicId) }),
        queryClient.invalidateQueries({ queryKey: ['room-invocation-options', organizationPublicId, projectPublicId] }),
      ])
      if (active.current) void options.refetch()
    },
    onError: (error) => {
      if (!active.current) return
      if (error instanceof PdoApiError && error.status === 409) {
        setDraft(current => ({ ...current, expectedExecutionRevision: '' }))
        void options.refetch()
        void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.agentDefinitions.list(organizationPublicId, projectPublicId) })
      }
    },
  })
  const busy = update.isPending || options.isFetching
  function choose(id: string) {
    const row = rows.find(item => item.option_id === id)
    if (row?.selectable) setDraft(current => selectExecutionOption(current, row))
  }
  return <div className="grid min-w-0 gap-4 px-5 py-4">
    <FieldGroup className="grid min-w-0 gap-3">
      <Field className="min-w-0">
        <FieldLabel htmlFor="agent-runtime-option">Execution option</FieldLabel>
        <NativeSelect id="agent-runtime-option" disabled={busy} value={draft.executionOptionId} onChange={event => choose(event.currentTarget.value)}>
          <NativeSelectOption value="">Retained: {draft.provider} / {draft.connectionId} / {draft.model} / {draft.harnessId}</NativeSelectOption>
          {draft.executionOptionId && !selected && <NativeSelectOption value={draft.executionOptionId} disabled>Retained selection - unavailable</NativeSelectOption>}
          {rows.map(row => <NativeSelectOption key={row.option_id} value={row.option_id} disabled={!row.selectable}>{row.label}{row.selectable ? '' : ' - unavailable'}</NativeSelectOption>)}
        </NativeSelect>
        <FieldDescription className="break-words" data-testid="runtime-retained-binding">{draft.provider} / {draft.connectionId} / {draft.model} / {draft.variantId || 'default variant'} / {draft.harnessId}</FieldDescription>
        {retained && <FieldDescription className="break-words" data-testid="execution-selection-detail">{executionReadinessText(retained)}</FieldDescription>}
        {retained && !retained.selectable && <p role="status" className="text-sm text-muted-foreground">The saved execution option is unavailable. Its binding is retained until you choose another option.</p>}
        {selected?.selectable && !selection.ok && <Button type="button" variant="outline" disabled={busy} onClick={() => choose(selected.option_id)}>Confirm current selection</Button>}
        {draft.executionOptionId && !selection.ok && <p role="status" className="text-sm text-muted-foreground">{selection.reason === 'selection_unavailable' ? 'The selected execution option is unavailable. Your selection is retained.' : 'Confirm the current execution selection before saving.'}</p>}
        <FieldDescription>Credentials stay in the provider connection. Saving changes the next launch configuration; it does not start a runtime.</FieldDescription>
      </Field>
    </FieldGroup>
    {options.isError && <Alert variant="destructive"><AlertTitle>Runtime options unavailable</AlertTitle><AlertDescription>{errorMessage(options.error)}</AlertDescription></Alert>}
    <Button type="button" variant="outline" disabled={busy} onClick={() => void options.refetch()}>{options.isFetching ? 'Loading options...' : 'Refresh execution options'}</Button>
    {update.isError && <Alert variant="destructive"><AlertTitle>Runtime configuration not saved</AlertTitle><AlertDescription>{errorMessage(update.error)}</AlertDescription></Alert>}
    {update.isSuccess && <Alert><AlertTitle>Runtime configuration saved</AlertTitle><AlertDescription>The persisted binding takes effect on the next launch.</AlertDescription></Alert>}
    <div className="flex justify-end"><Button disabled={!selection.ok || !changed || busy || options.isError} onClick={() => update.mutate()} type="button">{update.isPending && <Spinner />}{update.isPending ? 'Saving...' : 'Save runtime configuration'}</Button></div>
  </div>
}
