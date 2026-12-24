import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { ArrowLeft, ChevronRight, LockKeyhole } from 'lucide-react'

import { useAuth } from '@/components/auth/AuthProvider'
import { PageHeader } from '@/components/layout/PageLayout'
import { Button } from '@/components/ui/button'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { aiSettingsHref, aiSettingsOrigin } from '@/lib/harness-setup'
import {
  agentBuildsKey, type AgentBuild, type AgentDraft, type AgentScope, type AgentSummary, type AgentWrite, saveAgentBuild, savedAgentModel,
} from '@/lib/agent-builds-api'
import { organizationSettingsHarnessesRoute, projectAgentsRoute } from '@/lib/app-routes'
import { harnessCatalogKey, saveRuntimeSetup, type HarnessChoice, type ProjectRuntimeSetupSave } from '@/lib/harness-catalog-api'
import { PdoApiError } from '@/lib/pdo-api'
import { generatedProjectAgentName } from '@/lib/project-agent-name'
import { AgentNameField } from './add-agent/AgentSetupNameFields'
import { RuntimeModelField } from './add-agent/RuntimeModelField'
import { AgentIcon } from './add-agent/marketplace/agent-icon'
import { HarnessGrid } from './add-agent/marketplace/harness-catalog'

type Props = {
  scope: AgentScope
  choices: HarnessChoice[]
  organizationChoices: HarnessChoice[]
  roster: AgentSummary[]
  original?: AgentBuild
  setupStatus?: 'loading' | 'unavailable'
  onRetrySetups?: () => void
  onSaved: (id: string) => void
  onCancel: () => void
}

const stages = [
  'Choose a harness', 'Model provider', 'Harness and account', 'Name your agent', 'Role and instructions',
  'Capabilities and resources', 'Memory and continuity', 'Review and create',
]
const resourceGroups = [
  ['Skills', 'None attached', 'Skills are managed separately from this build.'],
  ['Tools & MCP', 'None attached', 'Tools and MCP servers follow organization and project limits.'],
  ['Knowledge', 'None attached', 'Project knowledge stays read-only until a resource has its own authorization check.'],
  ['Hooks & triggers', 'None attached', 'Hooks and triggers are attached after the agent is created.'],
] as const
const memoryRows = [
  ['Private memory', 'Created on save', 'Bound to this agent\u2019s immutable ID in this project. Model and harness changes keep the same individual.'],
  ['Project memory', 'Read access', 'Reads the collective memory of this project. Private notes stay private.'],
  ['Publishing findings', 'Project policy', 'Sharing a finding into project memory follows the project\u2019s publication policy and keeps the contributor.'],
  ['Continuity', 'One presence', 'One active presence at a time; sessions and history stay attributable to this agent.'],
] as const
const roles = { worker: 'Worker', manager: 'Manager', principal: 'Principal' } as const
const setupModel = (choice?: HarnessChoice) => choice?.setup
  ? choice.setup.model_id ?? 'Harness default' : 'Model not recorded'

export function HostedAgentBuilder({ scope, choices, organizationChoices, roster, original, setupStatus, onRetrySetups, onSaved, onCancel }: Props) {
  const { account } = useAuth()
  const cache = useQueryClient()
  const [step, setStep] = useState(original ? 4 : 0)
  const [draft, setDraft] = useState<AgentDraft>({
    name: original?.name ?? '', label: original?.label ?? '', description: original?.description ?? '',
    role: original?.role ?? 'worker', instructions: original?.instructions ?? '',
    harness_id: original?.harness_id ?? '', provider: original?.provider ?? '',
  })
  const [manual, setManual] = useState(Boolean(original))
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [unconfirmed, setUnconfirmed] = useState<AgentWrite>()
  const [modelId, setModelId] = useState<string | null>(null)
  const [confirmed, setConfirmed] = useState<HarnessChoice>()
  const [changingSetup, setChangingSetup] = useState(false)
  const setupAttempt = useRef<ProjectRuntimeSetupSave>(undefined)
  const saving = useRef(false)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const preserved = changingSetup ? undefined : original
  const match = (item: HarnessChoice) => item.harness_id === draft.harness_id && item.provider_key === draft.provider
  const projectChoice = choices.find(match)
  const offer = organizationChoices.find(match)
  const selected = projectChoice ?? offer ?? confirmed
  const canConfigure = Boolean(offer && (!offer.enabled || !offer.setup))
  const availableChoices = organizationChoices.length ? organizationChoices.map(item => choices.find(row =>
    row.harness_id === item.harness_id && row.provider_key === item.provider_key) ?? { ...item, enabled: false }) : choices
  const optionRows = original?.schema_version === 2 ? availableChoices.filter(item => item.setup ||
    organizationChoices.some(row => row.harness_id === item.harness_id && row.provider_key === item.provider_key))
    : availableChoices
  const providers = optionRows.filter(item => item.harness_id === draft.harness_id)
  const duplicate = roster.some(row => row.name === draft.name && row.agent_id !== original?.agent_id)
  const valid = /^[a-z][a-z0-9_-]{0,62}$/.test(draft.name)
  const named = draft.label.trim() && valid && !duplicate
  const harnessSetup = aiSettingsHref(organizationSettingsHarnessesRoute(scope), aiSettingsOrigin(projectAgentsRoute(scope)))
  const stage = preserved ? Math.max(step, 3) : (step > 0 && (!selected || (step >= 3 && !confirmed)) ? 0 : step)
  const go = (next: number) => { setError(''); setStep(next) }
  const patch = (change: Partial<AgentDraft>) => {
    setDraft(value => ({ ...value, ...change }))
    setError('')
  }

  function changeSetup() {
    setupAttempt.current = undefined
    setConfirmed(undefined)
    setChangingSetup(true)
    go(0)
  }

  function keepSavedSetup() {
    if (!original) return
    setupAttempt.current = undefined
    setConfirmed(undefined)
    setChangingSetup(false)
    patch({ harness_id: original.harness_id, provider: original.provider })
    go(4)
  }

  function choose(item: HarnessChoice) {
    setupAttempt.current = undefined
    setConfirmed(undefined)
    setModelId(item.setup?.model_id ?? null)
    patch({ harness_id: item.harness_id, provider: item.provider_key })
    go(1)
  }

  async function confirmSetup() {
    if (!selected || saving.current) return
    const body = setupAttempt.current ?? {
      operation_id: crypto.randomUUID(),
      expected_offer_version: offer?.version ?? projectChoice?.offer_version ?? 0,
      expected_selection_version: projectChoice?.version ?? 0,
      configuration: canConfigure ? { model_id: modelId } : null,
    }
    setupAttempt.current = body
    saving.current = true
    setPending(true)
    setError('')
    try {
      const choice = await saveRuntimeSetup(scope.organizationPublicId, scope.projectPublicId, selected, body)
      if (!mounted.current) return
      setupAttempt.current = undefined
      if (original?.schema_version === 2 && !choice.setup) {
        setError('Choose a configured setup for this agent.')
        return
      }
      setConfirmed(choice)
      go(3)
      void cache.invalidateQueries({ queryKey: harnessCatalogKey(scope.organizationPublicId, account?.user.id) })
    } catch (e) {
      if (e instanceof PdoApiError && e.status < 500 && e.status !== 408) setupAttempt.current = undefined
      if (e instanceof PdoApiError && e.status === 409) {
        await cache.invalidateQueries({ queryKey: harnessCatalogKey(scope.organizationPublicId, account?.user.id) })
        setStep(1)
      }
      setError(e instanceof PdoApiError ? e.message : 'Could not confirm this setup. Please retry.')
    } finally {
      saving.current = false
      setPending(false)
    }
  }

  async function save() {
    if (saving.current) return
    let body = unconfirmed
    if (!body) {
      if (!named) return
      const { harness_id, provider, ...fields } = draft
      const profile = { ...fields, label: fields.label.trim(), operation_id: crypto.randomUUID() }
      if (preserved) {
        body = { ...profile, setup_action: 'preserve', expected_revision: preserved.revision_id }
      } else {
        if (!confirmed) return
        const setup = {
          ...profile, harness_id, provider, selection_version: confirmed.version, offer_version: confirmed.offer_version,
          ...(confirmed.setup ? { expected_setup_id: confirmed.setup.id } : {}),
        }
        body = original ? { ...setup, setup_action: 'change', expected_revision: original.revision_id } : setup
      }
    }
    saving.current = true
    setPending(true)
    setError('')
    try {
      const receipt = await saveAgentBuild(scope, body, original?.agent_id)
      await cache.invalidateQueries({ queryKey: agentBuildsKey(scope, account?.user.id) })
      if (mounted.current) onSaved(receipt.agent_id)
    } catch (e) {
      if (!mounted.current) return
      if (!(e instanceof PdoApiError) || e.status >= 500 || e.status === 408 || e.status < 400) {
        setUnconfirmed(body)
        if (e instanceof PdoApiError && e.code === 'agent_build.setup_writes_paused') setError(e.message)
        void cache.invalidateQueries({ queryKey: agentBuildsKey(scope, account?.user.id) })
        void cache.invalidateQueries({ queryKey: harnessCatalogKey(scope.organizationPublicId, account?.user.id) })
        return
      }
      setUnconfirmed(undefined)
      if (e instanceof PdoApiError && e.code === 'agent_build.setup_changed') {
        await cache.invalidateQueries({ queryKey: harnessCatalogKey(scope.organizationPublicId, account?.user.id) })
        if (!mounted.current) return
        changeSetup()
      }
      if (e instanceof PdoApiError && e.code === 'agent_build.handle_taken') setStep(3)
      if (e instanceof PdoApiError && e.code === 'agent_build.stale') {
        await cache.invalidateQueries({ queryKey: agentBuildsKey(scope, account?.user.id) })
      }
      setError(e instanceof PdoApiError && e.code?.startsWith('agent_build.')
        ? e.message : 'Save could not be confirmed. Retry to check the same request.')
    } finally {
      saving.current = false
      setPending(false)
    }
  }

  const actions = <Button type="button" size="sm" disabled={pending} variant="ghost" onClick={onCancel}>Cancel</Button>
  const problem = error && <p role="alert" className="text-sm text-destructive">{error}</p>
  if (unconfirmed) return <div className="mx-auto grid w-full max-w-2xl justify-items-start gap-4">
    <PageHeader title="Check your save" />
    <p role="alert" className="text-sm">{error || <>We couldn’t confirm the save for {unconfirmed.label}.
      Retry the same request to finish saving or recover its receipt.</>}</p>
    <div className="flex gap-2">
      <Button size="sm" disabled={pending} onClick={() => void save()}>{pending ? 'Checking…' : 'Retry save'}</Button>
      {actions}
    </div>
  </div>
  if (!stage || (!preserved && !selected)) return <>
    <PageHeader title={original ? 'Change setup' : 'New agent'} description={stages[0] + '.'}
      actions={<>{original && <Button type="button" variant="outline" size="sm" onClick={keepSavedSetup}>Keep saved setup</Button>}{actions}</>} />
    {problem}
    {setupStatus === 'loading' && <p role="status">Loading available setups…</p>}
    {setupStatus === 'unavailable' && <div className="flex items-center gap-2">
      <p role="alert">Couldn’t load available setups.</p>
      <Button type="button" size="sm" variant="outline" onClick={onRetrySetups}>Try again</Button>
    </div>}
    {!setupStatus && !selected && draft.harness_id && <p role="status" className="text-sm">
      Your previous setup is unavailable. Your agent details are preserved.</p>}
    {setupStatus ? null : optionRows.length ? <HarnessGrid rows={optionRows} project choose canManage saving={undefined} onChange={choose} />
      : <div className="grid justify-items-start gap-3 rounded-lg border p-5 text-sm">
        <h2 className="font-medium">No setups selected</h2>
        <p className="text-muted-foreground">Choose a setup shared with this project in Providers &amp; harnesses.</p>
        <Button size="sm" asChild><Link to={harnessSetup}>Open Providers &amp; harnesses</Link></Button>
      </div>}
  </>
  return <div className="mx-auto grid w-full min-w-0 max-w-2xl grid-cols-1 gap-5 wrap-anywhere" data-testid="agent-builder">
    <div className="flex items-center gap-3 border-b pb-3">
      <AgentIcon icon={preserved?.harness_id ?? selected?.icon ?? draft.harness_id} size={32} />
      <span className="min-w-0 flex-1 truncate text-sm font-medium">
        {preserved ? preserved.harness_id : selected?.title}
        <span className="text-muted-foreground"> · {preserved ? savedAgentModel(preserved) : selected?.provider_label}</span>
      </span>
      <Button type="button" size="sm" disabled={pending} variant="ghost" onClick={changeSetup}>Change setup</Button>
    </div>
    <PageHeader title={stages[stage]} eyebrow={preserved ? 'Edit agent' : 'Step ' + stage + ' of 7'} actions={actions} />
    <fieldset className="grid min-w-0 grid-cols-1 gap-5" disabled={pending}>
      {stage === 1 && selected && <>
        <Field>
          <FieldLabel htmlFor="runtime-setup-provider">Provider</FieldLabel>
          {providers.length > 1 ? <Select value={selected.provider_key} onValueChange={value => {
            const provider = providers.find(item => item.provider_key === value)
            if (provider) choose(provider)
          }}>
            <SelectTrigger id="runtime-setup-provider" className="w-full">
              <SelectValue>{selected.provider_label}</SelectValue>
            </SelectTrigger>
            <SelectContent>{providers.map(item =>
              <SelectItem value={item.provider_key} key={item.provider_key}>{item.provider_label}</SelectItem>)}</SelectContent>
          </Select> : <p id="runtime-setup-provider" className="text-sm">{selected.provider_label}</p>}
        </Field>
        {canConfigure ? <RuntimeModelField key={selected.provider_key} organization={scope.organizationPublicId}
          provider={selected.provider_key} value={modelId} onChange={value => {
            setupAttempt.current = undefined
            setModelId(value)
          }} /> : <Field>
          <FieldLabel>Model</FieldLabel>
          <FieldDescription>{setupModel(selected)}</FieldDescription>
        </Field>}
      </>}
      {stage === 2 && selected && <div className="grid gap-2 rounded-lg border p-4 text-sm">
        <h2 className="font-medium">{selected.title}</h2>
        <p>{selected.provider_label} · {canConfigure ? modelId ?? 'Harness default' : setupModel(selected)}</p>
        <p className="leading-6 text-muted-foreground">Account connection is separate from saving this setup.</p>
      </div>}
      {stage === 3 && <AgentNameField value={draft} invalid={Boolean(draft.name) && !valid}
        collision={duplicate} onLabel={label => patch({ label, ...(!manual ? {
          name: label.trim() ? generatedProjectAgentName(label) : '',
        } : {}) })} onName={name => { setManual(true); patch({ name }) }} />}
      {stage === 4 && <>
        <div className="flex min-w-0 items-center gap-2 text-sm">
          <span className="min-w-0 flex-1 truncate">{draft.label} <span className="text-muted-foreground">@{draft.name}</span></span>
          <Button size="sm" variant="ghost" onClick={() => go(3)}>Edit name</Button>
        </div>
        <Field>
          <FieldLabel htmlFor="agent-role">Role</FieldLabel>
          <Select value={draft.role} onValueChange={value => patch({ role: value as AgentDraft['role'] })}>
            <SelectTrigger id="agent-role" className="w-full"><SelectValue>{roles[draft.role]}</SelectValue></SelectTrigger>
            <SelectContent>{Object.entries(roles).map(([id, title]) =>
              <SelectItem value={id} key={id}>{title}</SelectItem>)}</SelectContent>
          </Select>
          <FieldDescription>The role describes the work and grants no additional access.</FieldDescription>
        </Field>
        <Field>
          <FieldLabel htmlFor="agent-description">Description</FieldLabel>
          <Input id="agent-description" placeholder="What does this agent do?" value={draft.description}
            maxLength={2000} onChange={e => patch({ description: e.target.value })} />
        </Field>
        <Field>
          <FieldLabel htmlFor="agent-instructions">Instructions</FieldLabel>
          <Textarea id="agent-instructions" className="min-h-32 min-w-0 resize-y" maxLength={32000}
            placeholder="Describe the work, what to check and how to report results."
            value={draft.instructions} onChange={e => patch({ instructions: e.target.value })} />
          <FieldDescription>Project members can read this definition. Keep credentials out of it.</FieldDescription>
        </Field>
      </>}
      {stage === 5 && <>
        <div className="grid gap-1 rounded-lg border p-4 text-sm">
          <p className="leading-6 text-muted-foreground">Capabilities are assigned to this agent from organization and project limits.
            Nothing is attached in this build yet; a listing alone grants no access.</p>
        </div>
        <dl className="grid divide-y rounded-lg border px-4 text-sm">
          {resourceGroups.map(([title, state, body]) => (
            <div className="grid gap-1 py-3" key={title}>
              <div className="flex items-center justify-between gap-2">
                <dt className="font-medium">{title}</dt>
                <dd className="text-xs text-muted-foreground">{state}</dd>
              </div>
              <p className="text-xs leading-5 text-muted-foreground">{body}</p>
            </div>
          ))}
        </dl>
      </>}
      {stage === 6 && <>
        <div className="grid gap-1 rounded-lg border p-4 text-sm">
          <p className="leading-6 text-muted-foreground">
            Memory is created when {original ? 'Save changes' : 'Create agent'} completes; a cancelled run creates no agent and no memory.</p>
        </div>
        <dl className="grid divide-y rounded-lg border px-4 text-sm">
          {memoryRows.map(([title, state, body]) => (
            <div className="grid gap-1 py-3" key={title}>
              <div className="flex items-center justify-between gap-2">
                <dt className="font-medium">{title}</dt>
                <dd className="text-xs text-muted-foreground">{state}</dd>
              </div>
              <p className="text-xs leading-5 text-muted-foreground">{body}</p>
            </div>
          ))}
        </dl>
      </>}
      {stage === 7 && <div className="grid min-w-0 divide-y rounded-lg border px-4 text-sm">
        <div className="grid gap-1 py-3">
          <span className="text-xs font-medium text-muted-foreground">Harness</span>
          <span>{preserved ? preserved.harness_id : selected?.title}</span>
        </div>
        <div className="grid gap-1 py-3">
          <span className="text-xs font-medium text-muted-foreground">Provider &amp; model</span>
          <span>{preserved
            ? savedAgentModel(preserved)
            : selected?.provider_label + ' · ' + (canConfigure ? modelId ?? 'Harness default' : setupModel(selected))}</span>
        </div>
        <div className="flex min-w-0 items-center gap-2 py-3">
          <div className="grid min-w-0 flex-1 gap-1 break-words">
            <span className="text-xs font-medium text-muted-foreground">Identity</span>
            <span><strong>{draft.label}</strong>
              <span className="text-muted-foreground"> @{draft.name} · {roles[draft.role]}</span></span>
          </div>
          <Button size="sm" variant="ghost" onClick={() => go(3)}>Edit name</Button>
        </div>
        <div className="grid min-w-0 gap-2 py-4">
          <span className="text-xs font-medium text-muted-foreground">Instructions</span>
          {draft.description && <p className="break-words">{draft.description}</p>}
          <p className="whitespace-pre-wrap break-words leading-6 text-muted-foreground">
            {draft.instructions || 'No instructions yet.'}</p>
        </div>
        <div className="grid gap-1 py-3">
          <span className="text-xs font-medium text-muted-foreground">Capabilities</span>
          <span>None attached · managed separately from this build</span>
        </div>
        <div className="grid gap-2 py-3 text-muted-foreground">
          <span>Account deferred · {preserved ? savedAgentModel(preserved) : setupModel(confirmed)}</span>
          <span className="inline-flex items-center gap-1.5"><LockKeyhole className="size-3.5" />Memory: Private memory created on save</span>
        </div>
      </div>}
      {problem}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-4">
        <Button variant="ghost" size="sm" type="button" disabled={pending || (Boolean(preserved) && stage === 3)} onClick={() => go(stage - 1)}><ArrowLeft />Back</Button>
        {stage === 7
          ? <Button size="sm" type="button" disabled={!named || pending} onClick={() => void save()}>
            {pending ? 'Saving…' : original ? 'Save changes' : 'Create agent'}</Button>
          : <Button size="sm" type="button" disabled={pending || (stage >= 3 && !named)}
            onClick={() => stage === 2 ? void confirmSetup() : go(stage + 1)}>
            {pending ? 'Confirming…' : 'Continue'}<ChevronRight /></Button>}
      </div>
    </fieldset>
  </div>
}
