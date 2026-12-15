// Adapted from OpenAgents Workspace agent-setup-wizard.tsx and use-agent-submit.ts (Apache-2.0).
import { useQuery } from '@tanstack/react-query'
import { useEffect, useId, useRef, useState } from 'react'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import { loadAgentExecutionOptions, type SetupPreset, type SetupPresets } from '@/lib/agent-capabilities-api'
import { listAgentDefinitions } from '@/lib/agent-definitions-api'
import { executionOptionRows, type ExecutionOption, type ExecutionOptionsRequest, type ExecutionScope, type PilotPresetId } from '@/lib/agent-execution-option-state'
import { errorMessage } from '@/lib/pdo-api'
import { QUERY_KEYS } from '@/lib/query-policy'
import { generatedProjectAgentName } from '@/lib/project-agent-name'
import { AgentPresetSetupPanel, SetupContinue } from './AgentPresetSetupPanel'
import { AgentSetupAuthChoice, type AuthChoice } from './AgentSetupAuthChoice'
import { AgentSetupModelField } from './AgentSetupModelField'
import { AgentNameField, type SetupName } from './AgentSetupNameFields'
import { CodexBrowserSignIn, useCodexSetupAccount } from './CodexBrowserSignIn'
import { GlmConnectionSetup } from './GlmConnectionSetup'
import { MarketGallery } from './AgentPresetGallery'

type Stage = 'marketplace' | 'name' | 'account'

export function AgentExecutionSetup({ catalog, active, checking, onCancel, onContinue, onRecheck, scope }: {
  catalog: SetupPresets
  active: boolean
  checking: boolean
  onCancel: () => void
  onContinue: (presetId: PilotPresetId, option: ExecutionOption, name: SetupName) => void
  onRecheck: () => void
  scope: ExecutionScope
}) {
  const [stage, setStage] = useState<Stage>('marketplace')
  const [presetId, setPresetId] = useState<PilotPresetId | null>(null)
  const [name, setName] = useState<SetupName>({ name: '', label: '' })
  const [manualName, setManualName] = useState(false)
  const [authChoice, setAuthChoice] = useState<AuthChoice | null>(null)
  const [connectionId, setConnectionId] = useState('')
  const [optionId, setOptionId] = useState('')
  const heading = useRef<HTMLHeadingElement>(null)
  const selectedCard = useRef<HTMLElement | null>(null)
  const headingId = useId()
  const nameForm = useId()
  const entry = catalog.items.find(item => item.id === presetId)
  const attached = catalog.host.attachment !== 'required'
  const available = Boolean(entry && entry.state !== 'support_pending' && entry.state !== 'install_required' && attached)
  const showAccount = active && stage === 'account' && available
  const activeOptionQuery = showAccount && (presetId === 'codex' || Boolean(connectionId))
  const request: ExecutionOptionsRequest = {
    purpose: 'create',
    ...(presetId ? { setup_preset_id: presetId } : {}),
    ...(presetId === 'glm' && connectionId ? { connection_id: connectionId } : {}),
  }
  const account = useCodexSetupAccount(scope, showAccount && presetId === 'codex')
  const options = useQuery({
    queryKey: QUERY_KEYS.agentExecutionOptions(scope, request),
    queryFn: ({ signal }) => loadAgentExecutionOptions(scope, request, { signal }),
    enabled: activeOptionQuery, retry: false, staleTime: 0,
  })
  const roster = useQuery({
    queryKey: ['agent-setup-names', scope.viewerId, scope.organizationPublicId, scope.projectPublicId],
    queryFn: () => listAgentDefinitions(scope.organizationPublicId, scope.projectPublicId),
    enabled: active && available && stage === 'name',
    retry: false,
  })
  const rows = executionOptionRows(options.data)
  const selected = presetId === 'codex' ? rows.find(row => row.kind === 'native') :
    rows.find(row => row.option_id === optionId && row.binding.connection_id === connectionId)
  const allowed: AuthChoice = presetId === 'codex' ? 'subscription' : 'key'
  const codexReady = account.data?.state === 'authenticated' && !account.isError
  const choice = authChoice ?? (presetId === 'glm' || codexReady ? allowed : null)
  const ready = available && choice === allowed && Boolean(selected?.selectable) && !options.isError
    && (presetId !== 'codex' || codexReady)
  const checkingAccount = activeOptionQuery && (options.isFetching || (presetId === 'codex' && account.isFetching))
  const nameValid = /^[a-z][a-z0-9_-]{0,62}$/.test(name.name)
  const nameUsed = Boolean(roster.data?.items.some(agent => agent.name === name.name))
  const canName = Boolean(name.label.trim() && nameValid && !nameUsed && roster.isSuccess && !roster.isFetching && available)

  useEffect(() => {
    if (active && stage !== 'marketplace') heading.current?.focus()
    if (active && stage === 'marketplace') selectedCard.current?.focus()
  }, [active, stage])

  function pick(next: SetupPreset) {
    if ((next.id !== 'codex' && next.id !== 'glm') || next.state === 'support_pending' || !attached) return
    selectedCard.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    if (next.id !== presetId) {
      setOptionId('')
      setAuthChoice(null)
      setConnectionId('')
    }
    setPresetId(next.id)
    setStage('name')
  }

  function refreshOptions() {
    if (activeOptionQuery) void options.refetch()
    if (showAccount && presetId === 'codex') void account.refetch()
    onRecheck()
  }

  return <>
    <div className={stage !== 'marketplace' ? 'hidden' : undefined} hidden={stage !== 'marketplace'}>
      <MarketGallery catalog={catalog} active={active && stage === 'marketplace'} checking={checking}
        onCancel={onCancel} onPick={pick} onRecheck={onRecheck} />
    </div>
    {active && stage !== 'marketplace' && entry && <AgentPresetSetupPanel
      step={stage} preset={entry} host={catalog.host} heading={heading} headingId={headingId}
      onSelect={() => setStage('marketplace')} onCancel={onCancel}
      onBack={() => setStage(stage === 'account' ? 'name' : 'marketplace')}
      footer={stage === 'name'
        ? <SetupContinue form={nameForm} disabled={!canName} />
        : <SetupContinue disabled={!ready || checkingAccount}
          onClick={() => { if (presetId && selected && ready && !checkingAccount) onContinue(presetId, selected, name) }} />}
    >
      {stage === 'name' ? (
        <form id={nameForm} data-testid="agent-setup-details-step" className="grid gap-5"
          onSubmit={event => { event.preventDefault(); if (canName) setStage('account') }}>
          <AgentNameField value={name} invalid={Boolean(name.name && !nameValid)} collision={nameUsed}
            onLabel={label => setName(current => ({ label, name: manualName ? current.name : label.trim() ? generatedProjectAgentName(label) : '' }))}
            onName={next => { setManualName(true); setName(current => ({ ...current, name: next })) }} />
          {roster.isFetching && <p role="status" className="flex items-center gap-2 text-sm"><Spinner />Checking project names…</p>}
          {roster.isError && <Alert variant="destructive"><AlertTitle>Couldn’t check project names</AlertTitle>
            <AlertDescription>{errorMessage(roster.error)}
              <Button className="mt-2 w-fit" type="button" size="sm" variant="outline" onClick={() => void roster.refetch()}>Retry</Button>
            </AlertDescription>
          </Alert>}
        </form>
      ) : (
        <div className="grid gap-5" data-testid="agent-setup-account-step">
          <div className="flex min-w-0 flex-wrap items-center justify-between gap-2 rounded-md border border-border px-3 py-2">
            <div className="min-w-0">
              <p className="text-xs text-muted-foreground">Agent name</p>
              <p className="break-words text-sm font-medium">{name.label}</p>
            </div>
            <Button type="button" size="sm" variant="ghost" onClick={() => setStage('name')}>Edit name</Button>
          </div>
          <AgentSetupAuthChoice value={choice} allowed={allowed} onChange={setAuthChoice} />
          {choice === 'subscription' && presetId === 'codex' && available && (
            <CodexBrowserSignIn account={account} scope={scope} />
          )}
          {choice === 'key' && presetId === 'glm' && available && <GlmConnectionSetup
            organizationPublicId={scope.organizationPublicId} canManage={catalog.can_manage_connections}
            connectionId={connectionId} onSelect={id => { setConnectionId(id); setOptionId('') }}
            onRefreshOptions={refreshOptions} modelReady={rows.some(row => row.selectable)}
          />}
          {choice && (presetId === 'codex' || Boolean(connectionId)) && <AgentSetupModelField
            options={rows} selected={selected} busy={checkingAccount} onChange={setOptionId}
          />}
          {options.isError && <Alert variant="destructive"><AlertTitle>Setup options unavailable</AlertTitle>
            <AlertDescription>{errorMessage(options.error)}</AlertDescription></Alert>}
          <Button className="w-fit" disabled={checkingAccount || checking} type="button" variant="outline" onClick={refreshOptions}>
            {checking ? 'Checking…' : 'Recheck'}
          </Button>
        </div>
      )}
      {!available && <Alert variant="destructive"><AlertTitle>This setup is unavailable</AlertTitle>
        <AlertDescription>Recheck the project attachment and the local runtime before continuing.</AlertDescription></Alert>}
    </AgentPresetSetupPanel>}
  </>
}
