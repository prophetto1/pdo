import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { useAuth } from '@/components/auth/AuthProvider'
import { AgentExecutionSetup } from '@/components/agents/add-agent/AgentExecutionSetup'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { DialogFooter } from '@/components/ui/dialog'
import { Field, FieldDescription, FieldGroup, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Spinner } from '@/components/ui/spinner'
import { Textarea } from '@/components/ui/textarea'
import { agentCreationOutcomeUnknown, defaultProjectAgentDraft, generatedProjectAgentName, type ProjectAgentDraft, useCreateProjectAgent } from '@/hooks/use-create-project-agent'
import { codexSetupAccountKey, getSetupPresets, loadAgentExecutionOptions } from '@/lib/agent-capabilities-api'
import { getAgentProfile, listAgentDefinitions, type AgentDefinition } from '@/lib/agent-definitions-api'
import { completeExecutionBinding, draftExecutionBinding, executionOptionRows, executionReadinessText, executionSelectionForSubmit, selectExecutionOption, type ExecutionOption, type ExecutionOptionsRequest, type PilotPresetId } from '@/lib/agent-execution-option-state'
import { cn } from '@/lib/cn'
import { errorMessage, PdoApiError } from '@/lib/pdo-api'
import { QUERY_KEYS } from '@/lib/query-policy'

type BuilderProps = {
  formIdPrefix: string; onCancel: () => void
  onCreated: (agent: AgentDefinition) => void | Promise<void>
  onPendingChange?: (pending: boolean) => void
  organizationPublicId: string; projectPublicId: string
  submitLabel?: string; variant?: 'dialog' | 'page'
  enablePresetSetup?: boolean
}

/** Viewer/project changes unmount the old form and its request/mutation lifetime. */
export function AgentBuilderForm(props: BuilderProps) {
  const { account, isAuthenticated } = useAuth()
  if (!isAuthenticated || !account?.user.id) return null
  const key = JSON.stringify([account.user.id, props.organizationPublicId, props.projectPublicId])
  return <ScopedAgentBuilderForm key={key} {...props} viewerId={account.user.id} />
}

function ScopedAgentBuilderForm({ formIdPrefix, onCancel, onCreated, onPendingChange,
  organizationPublicId, projectPublicId, viewerId, submitLabel = 'Create agent', variant = 'page',
  enablePresetSetup = false,
}: BuilderProps & { viewerId: string }) {
  const [state, setState] = useState<ProjectAgentDraft>(defaultProjectAgentDraft)
  const [presetId, setPresetId] = useState<PilotPresetId | null>(null)
  const [defining, setDefining] = useState(false)
  const [handleEdited, setHandleEdited] = useState(false)
  const [instructionError, setInstructionError] = useState(false)
  const [reconciling, setReconciling] = useState(false)
  const [recoveryMessage, setRecoveryMessage] = useState('')
  const [retryConfirmed, setRetryConfirmed] = useState(false)
  const alive = useRef(false)
  const submitting = useRef(false)
  const definitionHeading = useRef<HTMLHeadingElement>(null)
  const instructions = useRef<HTMLTextAreaElement>(null)
  const scope = { viewerId, organizationPublicId, projectPublicId }
  const queryClient = useQueryClient()
  const presets = useQuery({
    queryKey: ['agent-setup-presets', viewerId, organizationPublicId, projectPublicId],
    queryFn: ({ signal }) => getSetupPresets(scope, signal),
    enabled: enablePresetSetup,
    retry: false,
  })
  const usePilot = enablePresetSetup && presets.data?.enabled === true
  const presetsSettled = !enablePresetSetup || presets.isSuccess
  const binding = draftExecutionBinding(state)
  const request: ExecutionOptionsRequest = {
    purpose: 'create',
    ...(completeExecutionBinding(binding) ? { selectedBinding: binding } : {}),
    ...(usePilot && presetId ? { setup_preset_id: presetId, connection_id: binding.connection_id } : {}),
  }
  const options = useQuery({
    queryKey: QUERY_KEYS.agentExecutionOptions(scope, request),
    // The key and AbortSignal capture this exact request generation. No placeholder from another key.
    queryFn: ({ signal }) => loadAgentExecutionOptions(scope, request, { signal }),
    enabled: presetsSettled && (!usePilot || (defining && presetId !== null)),
    retry: false, staleTime: 0,
  })
  const create = useCreateProjectAgent({ organizationPublicId, projectPublicId, onCreated,
    onError: (error) => {
      if (error instanceof PdoApiError && error.status === 409) {
        setState(current => ({ ...current, expectedExecutionRevision: '' }))
        if (error.code === 'agent_setup.codex_account_required') {
          setDefining(false)
          void queryClient.invalidateQueries({ queryKey: codexSetupAccountKey(scope) })
          return
        }
        void options.refetch()
      }
    },
  })
  useEffect(() => { onPendingChange?.(create.isPending) }, [create.isPending, onPendingChange])
  useEffect(() => () => { onPendingChange?.(false) }, [onPendingChange])
  useEffect(() => { if (defining) definitionHeading.current?.focus() }, [defining])
  useEffect(() => {
    alive.current = true
    return () => { alive.current = false }
  }, [])
  const rows = executionOptionRows(options.data)
  const selected = rows.find(row => row.option_id === state.executionOptionId)
  const selection = executionSelectionForSubmit(state, options.data)
  const unknown = create.isError && agentCreationOutcomeUnknown(create.error)
  const codexAccountRequired = create.error instanceof PdoApiError && create.error.code === 'agent_setup.codex_account_required'
  const busy = options.isFetching || create.isPending
  const nameValid = /^[a-z][a-z0-9_-]{0,62}$/.test(state.name)
  const canSubmit = Boolean((usePilot ? nameValid : state.name.trim()) && state.label.trim() && selection.ok
    && !busy && !options.isError && (!unknown || (usePilot && retryConfirmed)))
  const isDialog = variant === 'dialog'
  const fieldId = (name: string) => `${formIdPrefix}-${name}`
  function choose(id: string) {
    const row = rows.find(item => item.option_id === id)
    if (row?.selectable) setState(current => selectExecutionOption(current, row))
  }
  function continueSetup(nextPreset: PilotPresetId, option: ExecutionOption) {
    if (codexAccountRequired) create.reset()
    setState(current => selectExecutionOption(current, option))
    setPresetId(nextPreset)
    setDefining(true)
  }

  async function checkCreateOutcome() {
    if (reconciling || !create.variables) return
    const submitted = create.variables.draft
    setReconciling(true)
    setRecoveryMessage('')
    try {
      const roster = await listAgentDefinitions(organizationPublicId, projectPublicId)
      if (!alive.current) return
      const existing = roster.items.find(agent => agent.name === submitted.name)
      if (!existing) {
        setRecoveryMessage('The project has no agent with this handle. You can try again.')
        setRetryConfirmed(true)
        return
      }
      const profile = await getAgentProfile(organizationPublicId, projectPublicId, existing.public_id)
      if (!alive.current) return
      if (
        profile.label === submitted.label.trim() && profile.role === submitted.role
        && profile.description === (submitted.description?.trim() ?? '') && profile.instruction?.trim() === submitted.instruction.trim()
        && profile.provider === submitted.provider && profile.connection_id === submitted.connectionId
        && profile.model === submitted.model && (profile.variant_id ?? '') === submitted.variantId
        && profile.harness_id === submitted.harnessId
      ) {
        await onCreated(profile)
      } else {
        setRecoveryMessage('An agent with this handle has different saved details. Open the project roster to review it.')
      }
    } catch (error) {
      if (alive.current) setRecoveryMessage(errorMessage(error))
    } finally {
      if (alive.current) setReconciling(false)
    }
  }

  async function submit() {
    if (!canSubmit || !options.data || submitting.current) return
    if (usePilot && !state.instruction.trim()) {
      setInstructionError(true)
      instructions.current?.focus()
      return
    }
    submitting.current = true
    setRetryConfirmed(false)
    setRecoveryMessage('')
    try {
      await create.mutateAsync({ draft: state, snapshot: options.data, setupPresetId: usePilot ? presetId ?? undefined : undefined })
    } catch {
      // The mutation owns the visible error and preserves the draft.
    } finally {
      submitting.current = false
    }
  }

  const formBody = <div className={cn('grid min-w-0', isDialog ? 'gap-3' : 'gap-4')}>
    {usePilot && <h2 className="text-base font-semibold" ref={definitionHeading} tabIndex={-1}>Define the agent</h2>}
    <FieldGroup className="!gap-3 grid min-w-0 grid-cols-1 sm:grid-cols-2">
      <Field className="gap-1.5 sm:col-span-2">
        <FieldLabel htmlFor={fieldId('label')}>{usePilot ? 'Display name' : 'Name'}</FieldLabel>
        <Input autoComplete="off" autoFocus={isDialog} className="h-10 w-full" id={fieldId('label')} maxLength={200}
          onChange={event => { const label = event.currentTarget.value; setState(current => ({ ...current, label, name: handleEdited ? current.name : generatedProjectAgentName(label) })) }}
          placeholder="Researcher" value={state.label} />
      </Field>
      {usePilot && <Field className="gap-1.5">
        <FieldLabel htmlFor={fieldId('handle')}>Handle</FieldLabel>
        <Input autoComplete="off" id={fieldId('handle')} maxLength={63} value={state.name}
          aria-invalid={Boolean(state.name) && !nameValid}
          onChange={event => { const name = event.target.value; setHandleEdited(true); setState(current => ({ ...current, name })) }} />
        {state.name && !nameValid && <FieldDescription>Start with a lowercase letter. Use lowercase letters, numbers, hyphens, and underscores.</FieldDescription>}
      </Field>}
      <Field className="min-w-0 gap-1.5 sm:col-span-2">
        <FieldLabel htmlFor={fieldId('execution')}>Execution option</FieldLabel>
        {!usePilot && <Select disabled={busy} onValueChange={choose} value={state.executionOptionId}>
          <SelectTrigger className="h-10 w-full min-w-0" id={fieldId('execution')}><SelectValue placeholder={options.isPending ? 'Loading options...' : 'Select execution option'}>{selected?.label ?? (state.executionOptionId ? 'Retained selection - unavailable' : null)}</SelectValue></SelectTrigger>
          <SelectContent>
            {state.executionOptionId && !selected && <SelectItem value={state.executionOptionId} disabled>Retained selection - unavailable</SelectItem>}
            {rows.map(row => <SelectItem disabled={!row.selectable} key={row.option_id} value={row.option_id}>{row.label}{row.selectable ? '' : ' - unavailable'}</SelectItem>)}
          </SelectContent>
        </Select>}
        {selected ? <FieldDescription className="break-words" data-testid="execution-selection-detail">
          {selected.binding.provider} / {selected.binding.connection_id} / {selected.binding.model} / {selected.binding.variant_id ?? 'default variant'} / {selected.binding.harness_id}<br />
          {executionReadinessText(selected)}
        </FieldDescription> : state.executionOptionId ? <FieldDescription className="break-words">Retained: {state.provider} / {state.connectionId} / {state.model} / {state.harnessId}. This selection is unavailable.</FieldDescription> : null}
        {selected?.selectable && !selection.ok && <Button type="button" variant="outline" disabled={busy} onClick={() => choose(selected.option_id)}>Confirm current selection</Button>}
        {state.executionOptionId && !selection.ok && <p role="status" className="text-sm text-muted-foreground">{selection.reason === 'selection_changed' ? 'This execution option changed. Confirm the current selection before continuing.' : selection.reason === 'selection_unavailable' ? 'The selected execution option is unavailable. Your draft is retained.' : 'Confirm a current execution option before continuing.'}</p>}
        {usePilot ? <FieldDescription>
          Private memory is created with the agent. {selected?.readiness.tools === 'unsupported'
            ? 'This execution option supports conversation. Project access follows the existing policies.'
            : 'Effective tools and project access follow the current runtime and project policies.'}
        </FieldDescription> : <FieldDescription>Credentials are configured separately. Selecting an option does not launch a runtime.</FieldDescription>}
      </Field>
      <Field className="gap-1.5">
        <FieldLabel htmlFor={fieldId('role')}>Role</FieldLabel>
        <Select onValueChange={role => setState(current => ({ ...current, role: role as ProjectAgentDraft['role'] }))} value={state.role}>
          <SelectTrigger className="h-10 w-full" id={fieldId('role')}><SelectValue>{({ worker: 'Worker', manager: 'Manager', principal: 'Principal' })[state.role]}</SelectValue></SelectTrigger>
          <SelectContent><SelectItem value="worker">Worker</SelectItem><SelectItem value="manager">Manager</SelectItem><SelectItem value="principal">Principal</SelectItem></SelectContent>
        </Select>
      </Field>
      {usePilot && <Field className="gap-1.5 sm:col-span-2">
        <FieldLabel htmlFor={fieldId('purpose')}>Purpose</FieldLabel>
        <Textarea id={fieldId('purpose')} maxLength={2_000} rows={2} value={state.description ?? ''}
          onChange={event => { const description = event.target.value; setState(current => ({ ...current, description })) }} />
      </Field>}
      <Field className="gap-1.5 sm:col-span-2">
        <FieldLabel htmlFor={fieldId('instructions')}>{usePilot ? 'Standing instructions' : 'Instructions'}</FieldLabel>
        <Textarea className={cn('resize-y text-sm', isDialog ? 'min-h-24' : 'min-h-32')} id={fieldId('instructions')} maxLength={100_000}
          ref={instructions} aria-required={usePilot || undefined} aria-invalid={instructionError || undefined}
          aria-describedby={instructionError ? fieldId('instructions-error') : undefined}
          onChange={event => { const instruction = event.currentTarget.value; setInstructionError(false); setState(current => ({ ...current, instruction })) }}
          placeholder={usePilot ? undefined : 'Optional instructions for this agent.'} rows={isDialog ? 4 : 6} value={state.instruction} />
        {instructionError && <p className="text-sm text-destructive" id={fieldId('instructions-error')} role="alert">Enter the agent’s standing instructions.</p>}
      </Field>
    </FieldGroup>
    {options.isError && <Alert variant="destructive"><AlertTitle>Execution options unavailable</AlertTitle><AlertDescription>{errorMessage(options.error)}</AlertDescription></Alert>}
    <Button type="button" variant="outline" disabled={busy} onClick={() => void options.refetch()}>{options.isFetching ? 'Loading options...' : 'Refresh execution options'}</Button>
    {create.isError && <Alert variant="destructive"><AlertTitle>{unknown ? 'Agent creation outcome unknown' : 'Agent creation failed'}</AlertTitle><AlertDescription>{unknown ? 'The response was lost or incomplete. Check the project agent list before creating another agent; this request will not be retried automatically.' : errorMessage(create.error)}</AlertDescription></Alert>}
    {usePilot && unknown && !retryConfirmed && <Button type="button" variant="outline" disabled={reconciling} onClick={() => void checkCreateOutcome()}>
      {reconciling ? 'Checking…' : 'Check project agents'}
    </Button>}
    {recoveryMessage && <p role="status" className="text-sm">{recoveryMessage}</p>}
  </div>
  if (enablePresetSetup && presets.isError) return <Alert variant="destructive">
    <AlertTitle>Agent setup unavailable</AlertTitle>
    <AlertDescription>{errorMessage(presets.error)}</AlertDescription>
    <Button type="button" variant="outline" onClick={() => void presets.refetch()}>Retry</Button>
  </Alert>
  if (!presetsSettled) return <p role="status" className="flex items-center gap-2 text-sm"><Spinner />Loading agent setup…</p>

  const form = <form aria-busy={create.isPending} className={cn('min-h-0 min-w-0', isDialog
    ? 'grid h-full grid-rows-[minmax(0,1fr)_auto] overflow-hidden' : 'max-w-[var(--page-focused-content-max)]')}
    onSubmit={event => { event.preventDefault(); void submit() }}>
    {isDialog ? <ScrollArea className="h-full min-h-0 overflow-hidden" viewportClassName="px-5 py-4">{formBody}</ScrollArea> : formBody}
    <DialogFooter className={cn('flex-row flex-wrap justify-end gap-2', isDialog ? 'shrink-0 border-t border-border bg-background px-5 py-3' : 'pt-3')}>
      {usePilot && <Button className="h-10" type="button" variant="ghost" disabled={create.isPending || (unknown && !retryConfirmed)} onClick={() => setDefining(false)}>Back</Button>}
      <Button className="h-10" disabled={create.isPending} onClick={onCancel} type="button" variant="outline">Cancel</Button>
      <Button className="h-10" disabled={!canSubmit} type="submit">{create.isPending && <Spinner />}{create.isPending ? 'Creating...' : submitLabel}</Button>
    </DialogFooter>
  </form>
  return usePilot && presets.data ? <>
    <div hidden={defining}>
      {codexAccountRequired && <Alert variant="destructive" className="mb-4">
        <AlertTitle>Check your Codex sign-in</AlertTitle>
        <AlertDescription>Your agent details have been kept.</AlertDescription>
      </Alert>}
      <AgentExecutionSetup catalog={presets.data} scope={scope} onCancel={onCancel}
        onContinue={continueSetup} onRecheck={() => { void presets.refetch() }} />
    </div>
    {defining && form}
  </> : form
}
