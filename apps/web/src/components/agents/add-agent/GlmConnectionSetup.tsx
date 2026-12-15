import { useEffect, useRef, useState, type FormEvent } from 'react'
import { CredentialEditor } from '@/components/organization-settings/AiCatalogSettings'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Field, FieldLabel } from '@/components/ui/field'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { agentCreationOutcomeUnknown } from '@/hooks/use-create-project-agent'
import { useProviderTargets } from '@/hooks/use-provider-catalog'
import {
  useCreateProviderConnection, usePatchProviderConnection, useProviderConnections, useStartProviderAction,
} from '@/hooks/use-provider-connections'
import {
  cancelProviderAction, getProviderConnection, replaceProviderCredential, setProviderTargetPolicy,
  subscribeToProviderAction, type ProviderActionAccepted, type ProviderConnectionDetail,
} from '@/lib/organization-ai-api'
import { errorMessage } from '@/lib/pdo-api'

const standardTarget = { capability: 'llm', provider_id: 'zai', model_id: 'glm-5.3', variant_id: 'low' } as const
const terminalEvents = new Set(['succeeded', 'failed', 'cancelled'])

type GlmConnectionSetupProps = {
  organizationPublicId: string
  canManage: boolean
  connectionId: string
  onSelect: (connectionId: string) => void
  onRefreshOptions: () => void
  modelReady: boolean
}

export function GlmConnectionSetup({
  organizationPublicId, canManage, connectionId, onSelect, onRefreshOptions, modelReady,
}: GlmConnectionSetupProps) {
  const connections = useProviderConnections({
    organizationPublicId, capability: 'llm', providerId: 'zai', includeDisabled: canManage, limit: 100,
  })
  const compatible = (connections.data?.items ?? []).filter(connection =>
    connection.endpoint_profile_id === 'zai.official' && connection.auth_method_id === 'zai.api-key'
    && connection.connection_kind === 'api' && (canManage || connection.enabled),
  )
  const matching = compatible.find(item => item.public_id === connectionId)
  const create = useCreateProviderConnection(organizationPublicId)
  const patch = usePatchProviderConnection(organizationPublicId)
  const [recent, setRecent] = useState<ProviderConnectionDetail>()
  const connection = recent?.public_id === connectionId && recent.version >= (matching?.version ?? 0)
    ? recent : matching
  const [label, setLabel] = useState('Z.AI Standard')
  const [key, setKey] = useState('')
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [unknownCreation, setUnknownCreation] = useState(false)
  const alive = useRef(false)
  const savingRef = useRef(false)

  useEffect(() => {
    alive.current = true
    return () => { alive.current = false }
  }, [])

  async function save(event: FormEvent) {
    event.preventDefault()
    if (!canManage || savingRef.current || unknownCreation) return
    const apiKey = key.trim()
    const selectedConnection = connection
    if (!selectedConnection && (!label.trim() || !apiKey)) return
    if (selectedConnection && !selectedConnection.secret_present && !apiKey) return

    savingRef.current = true
    setSaving(true)
    setSaveError('')
    setKey('')
    let createdId = selectedConnection?.public_id
    try {
      let current = selectedConnection ? await getProviderConnection(organizationPublicId, selectedConnection.public_id) : null
      if (!alive.current) return
      if (current === null) {
        current = await create.mutateAsync({
          label: label.trim(), provider_id: 'zai', connection_kind: 'api', auth_method_id: 'zai.api-key',
          capabilities: ['llm'], endpoint_profile_id: 'zai.official', enabled: false,
        })
        createdId = current.public_id
        if (!alive.current) return
        setRecent(current)
        onSelect(current.public_id)
      }
      if (current.provider_id !== 'zai' || current.endpoint_profile_id !== 'zai.official'
        || current.auth_method_id !== 'zai.api-key' || current.connection_kind !== 'api') {
        throw new Error('The selected connection is no longer a Z.AI Standard connection.')
      }
      if (apiKey) {
        const schema = current.credential_schema
        if (!schema?.fields.some(field => field.field_id === 'api_key')) {
          throw new Error('The Z.AI Standard credential schema is unavailable.')
        }
        current = await replaceProviderCredential(organizationPublicId, current.public_id, {
          credential_schema_id: schema.schema_id, credential_schema_version: schema.version,
          expected_version: current.version, fields: { api_key: apiKey },
        })
        if (!alive.current) return
        setRecent(current)
      }
      if (!current.enabled) {
        current = await patch.mutateAsync({
          publicId: current.public_id, input: { enabled: true, expected_version: current.version },
        })
        if (!alive.current) return
      }
      setRecent(current)
      void connections.refetch()
      onRefreshOptions()
    } catch (error) {
      if (!alive.current) return
      if (!createdId && agentCreationOutcomeUnknown(error)) {
        setUnknownCreation(true)
        setSaveError('The save response was interrupted. Select the connection if it appears in the refreshed list.')
      } else {
        setSaveError('Connection setup did not finish. Review the saved progress and try the remaining step.')
        if (createdId) {
          const refreshed = await getProviderConnection(organizationPublicId, createdId).catch(() => null)
          if (refreshed && alive.current) setRecent(refreshed)
        }
      }
      if (alive.current) void connections.refetch()
    } finally {
      savingRef.current = false
      if (alive.current) setSaving(false)
    }
  }

  return (
    <div className="grid gap-3">
      {compatible.length > 0 && <Field>
        <FieldLabel htmlFor="glm-standard-connection">Z.AI Standard connection</FieldLabel>
        <Select disabled={saving} onValueChange={id => {
          setUnknownCreation(false)
          setSaveError('')
          setKey('')
          onSelect(id)
        }} value={connectionId}>
          <SelectTrigger className="w-full" id="glm-standard-connection"><SelectValue placeholder="Choose connection">{connection?.label}</SelectValue></SelectTrigger>
          <SelectContent>
            {compatible.map(item => <SelectItem key={item.public_id} value={item.public_id}>
              {item.label}{item.enabled ? '' : ' · disabled'}
            </SelectItem>)}
          </SelectContent>
        </Select>
      </Field>}
      {connections.isError && <Alert variant="destructive">
        <AlertTitle>Connections unavailable</AlertTitle>
        <AlertDescription>{errorMessage(connections.error)}</AlertDescription>
        <Button className="mt-2" type="button" size="sm" variant="outline" onClick={() => void connections.refetch()}>Retry</Button>
      </Alert>}
      {!canManage && !modelReady && <p className="text-sm text-muted-foreground">
        Ask an organization owner to connect Z.AI Standard and verify GLM-5.3 for this project.
      </p>}
      {canManage && (!connection?.enabled || !connection.secret_present) && !connections.isPending && !connections.isError && (
        <form className="grid gap-3" onSubmit={save}>
          {!connection && <Field>
            <FieldLabel htmlFor="glm-standard-label">Connection label</FieldLabel>
            <Input id="glm-standard-label" maxLength={120} onChange={event => setLabel(event.target.value)} required value={label} />
          </Field>}
          {!connection?.secret_present && <Field>
            <FieldLabel htmlFor="glm-standard-key">Z.AI Standard API key</FieldLabel>
            <Input autoComplete="off" id="glm-standard-key" onChange={event => setKey(event.target.value)} required type="password" value={key} />
          </Field>}
          <Button disabled={saving || unknownCreation} type="submit">{saving ? 'Saving…' : 'Save and enable connection'}</Button>
          {unknownCreation && <Button type="button" variant="outline" disabled={connections.isFetching} onClick={() => {
            setUnknownCreation(false)
            setSaveError('')
          }}>Start a new connection</Button>}
        </form>
      )}
      {canManage && connection?.enabled && connection.secret_present && <>
        <CredentialEditor connection={connection} organizationPublicId={organizationPublicId} allowRevoke={false}
          onSaved={() => { void connections.refetch(); onRefreshOptions() }} />
        <GlmVerification key={connection.public_id} connection={connection}
          organizationPublicId={organizationPublicId}
          onRefresh={() => { void connections.refetch(); onRefreshOptions() }} />
      </>}
      {saveError && <p role="alert" className="text-sm text-destructive">{saveError}</p>}
    </div>
  )
}

function GlmVerification({ connection, organizationPublicId, onRefresh }: {
  connection: ProviderConnectionDetail
  organizationPublicId: string
  onRefresh: () => void
}) {
  const targets = useProviderTargets({ organizationPublicId, capability: 'llm', providerId: 'zai', query: 'glm-5.3' })
  const target = targets.data?.items.find(item => item.target.capability === 'llm'
    && item.target.model_id === standardTarget.model_id && item.target.variant_id === standardTarget.variant_id)
  const start = useStartProviderAction(organizationPublicId)
  const [action, setAction] = useState<ProviderActionAccepted | null>(null)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const [allowing, setAllowing] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [reconnect, setReconnect] = useState(0)
  const [interrupted, setInterrupted] = useState(false)
  const position = useRef({ sequence: 0, version: 0 })
  const refresh = useRef(onRefresh)

  useEffect(() => { refresh.current = onRefresh }, [onRefresh])
  useEffect(() => {
    if (!action) return
    let finished = false
    return subscribeToProviderAction(organizationPublicId, action.action_public_id, {
      onError: () => { if (!finished) setInterrupted(true) },
      onEvent: event => {
        if (event.sequence <= position.current.sequence) return
        position.current = { sequence: event.sequence, version: event.action_version }
        setInterrupted(false)
        setStatus(event.event_type)
        if (terminalEvents.has(event.event_type)) {
          finished = true
          setAction(null)
          void targets.refetch()
          refresh.current()
        }
      },
    }, position.current.sequence)
  }, [action, organizationPublicId, reconnect, targets.refetch])

  async function allow() {
    setAllowing(true)
    setError('')
    try {
      await setProviderTargetPolicy(organizationPublicId, { target: standardTarget, enabled: true, expected_version: target?.policy?.version ?? 0 })
      await targets.refetch()
      onRefresh()
    } catch (err) {
      setError(errorMessage(err))
      void targets.refetch()
    } finally {
      setAllowing(false)
    }
  }

  async function verify() {
    setError('')
    try {
      const accepted = await start.mutateAsync({
        publicId: connection.public_id,
        input: { action: 'verify', expected_version: connection.version, capability: 'llm', target: standardTarget, verification_kind: 'runtime' },
      })
      position.current = { sequence: 0, version: accepted.action_version }
      setInterrupted(false)
      setStatus(accepted.status)
      setAction(accepted)
    } catch (err) {
      setError(errorMessage(err))
      onRefresh()
    }
  }

  async function cancel() {
    if (!action || cancelling) return
    setCancelling(true)
    try {
      await cancelProviderAction(organizationPublicId, action.action_public_id, {
        expected_version: position.current.version, reason_code: 'user_requested',
      })
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setCancelling(false)
    }
  }

  if (targets.isPending) return <p role="status" className="text-sm text-muted-foreground">Loading model access…</p>
  if (!target?.packaged) return <p role="status" className="text-sm text-muted-foreground">GLM-5.3 is unavailable. Recheck setup after the provider runtime is ready.</p>

  return (
    <div className="grid gap-2 rounded-lg border border-border px-3 py-3">
      <span className="text-sm font-medium">GLM-5.3 access · Low reasoning</span>
      {!target.policy?.enabled
        ? <Button disabled={allowing} onClick={() => void allow()} type="button" variant="outline">Allow GLM-5.3</Button>
        : <>
          <p className="text-xs text-muted-foreground">Runtime verification sends a test request using this Z.AI account and may use its API balance.</p>
          <Button disabled={start.isPending || Boolean(action)} onClick={() => void verify()} type="button" variant="outline">Verify runtime</Button>
        </>}
      {action && <Button disabled={cancelling} type="button" variant="ghost" onClick={() => void cancel()}>Cancel verification</Button>}
      {action && interrupted && <Button type="button" variant="ghost" onClick={() => setReconnect(value => value + 1)}>Reconnect verification</Button>}
      {status && <p role="status" className="text-sm text-muted-foreground">
        {interrupted ? 'Verification connection interrupted.' : status === 'succeeded' ? 'Verification succeeded.' :
          status === 'failed' ? 'Verification failed. Check the account and try again.' :
          status === 'cancelled' ? 'Verification cancelled.' : 'Verification in progress…'}
      </p>}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </div>
  )
}
