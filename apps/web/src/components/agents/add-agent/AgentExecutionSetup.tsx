// Adapted from OpenAgents AgentSetup's gallery-to-wizard selection and readiness refresh.
import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { loadAgentExecutionOptions, type SetupPreset, type SetupPresets } from '@/lib/agent-capabilities-api'
import {
  executionOptionRows, type ExecutionOption, type ExecutionOptionsRequest, type ExecutionScope, type PilotPresetId,
} from '@/lib/agent-execution-option-state'
import { QUERY_KEYS } from '@/lib/query-policy'
import { AgentPresetSetupPanel } from './AgentPresetSetupPanel'
import { AgentSetupModelField } from './AgentSetupModelField'
import { CodexBrowserSignIn, useCodexSetupAccount } from './CodexBrowserSignIn'
import { GlmConnectionSetup } from './GlmConnectionSetup'
import { MarketGallery } from './AgentPresetGallery'

export function AgentExecutionSetup({ catalog, onCancel, onContinue, onRecheck, scope }: {
  catalog: SetupPresets
  onCancel: () => void
  onContinue: (presetId: PilotPresetId, option: ExecutionOption) => void
  onRecheck: () => void
  scope: ExecutionScope
}) {
  const [presetId, setPresetId] = useState<PilotPresetId | null>(null)
  const [connectionId, setConnectionId] = useState('')
  const [optionId, setOptionId] = useState('')
  const panelHeading = useRef<HTMLHeadingElement>(null)
  const entry = catalog.items.find(item => item.id === presetId && item.state !== 'support_pending')
  const request: ExecutionOptionsRequest = {
    purpose: 'create',
    ...(presetId ? { setup_preset_id: presetId } : {}),
    ...(presetId === 'glm' && connectionId ? { connection_id: connectionId } : {}),
  }
  const available = Boolean(entry && (presetId === 'codex' || connectionId))
  const account = useCodexSetupAccount(scope, available && presetId === 'codex')
  const options = useQuery({
    queryKey: QUERY_KEYS.agentExecutionOptions(scope, request),
    queryFn: ({ signal }) => loadAgentExecutionOptions(scope, request, { signal }),
    enabled: available, retry: false, staleTime: 0,
  })
  const rows = executionOptionRows(options.data)
  const selected = presetId === 'codex' ? rows.find(row => row.kind === 'native') :
    rows.find(row => row.option_id === optionId && row.binding.connection_id === connectionId)
  const codexReady = account.data?.state === 'authenticated' && !account.isError
  const ready = Boolean(selected?.selectable && !options.isError && (presetId !== 'codex' || codexReady))
  const pending = available && (options.isFetching || (presetId === 'codex' && account.isFetching))

  useEffect(() => { if (presetId) panelHeading.current?.focus() }, [presetId])

  function pick(next: SetupPreset) {
    if (next.state === 'support_pending' || (next.id !== 'codex' && next.id !== 'glm')) return
    if (next.id === presetId) {
      panelHeading.current?.focus()
      return
    }
    setPresetId(next.id)
    setOptionId('')
  }

  function refreshOptions() {
    if (available) void options.refetch()
    if (presetId === 'codex') void account.refetch()
    onRecheck()
  }

  const panel = entry ? <AgentPresetSetupPanel
    host={catalog.host} preset={entry} heading={panelHeading} error={options.error}
    pending={pending}
    canContinue={ready} onRecheck={refreshOptions}
    onContinue={() => { if (presetId && selected && ready && !pending) onContinue(presetId, selected) }}
  >
    {presetId === 'codex' && <CodexBrowserSignIn account={account} scope={scope} />}
    {presetId === 'glm' && <GlmConnectionSetup
      organizationPublicId={scope.organizationPublicId}
      canManage={catalog.can_manage_connections}
      connectionId={connectionId}
      onSelect={id => { setConnectionId(id); setOptionId('') }}
      onRefreshOptions={refreshOptions}
      modelReady={rows.some(row => row.selectable)}
    />}
    {(presetId === 'codex' || connectionId !== '') && <AgentSetupModelField
      options={rows} selected={selected} busy={available && options.isFetching} onChange={setOptionId}
    />}
  </AgentPresetSetupPanel> : null

  return (
    <section aria-labelledby="agent-execution-setup-heading" className="grid gap-4">
      <h2 className="text-base font-semibold" id="agent-execution-setup-heading">Set up execution</h2>
      <MarketGallery entries={catalog.items} selected={presetId} ready={ready} onPick={pick} panel={panel} />
      <div className="flex justify-end">
        <Button className="h-10" onClick={onCancel} type="button" variant="outline">Cancel</Button>
      </div>
    </section>
  )
}
