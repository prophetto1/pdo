import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ExternalLink,
  KeyRound,
  Plus,
  Search,
  ShieldAlert,
  TestTube2,
  Trash2,
} from 'lucide-react'

import {
  listAllProviderCatalog,
  listAllProviderConnections,
  listAllProviderTargets,
  PROVIDER_CAPABILITIES,
  targetDisplayName,
  targetTechnicalId,
} from '@/components/organization-settings/organization-ai-catalog-data'
import { AiConfigurationPageHeader } from '@/components/organization-settings/AiConfigurationPageHeader'
import {
  Accordion,
  AccordionContent,
  AccordionItem,
  AccordionTrigger,
} from '@/components/ui/accordion'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from '@/components/ui/alert-dialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyTitle,
} from '@/components/ui/empty'
import { Field, FieldDescription, FieldLabel } from '@/components/ui/field'
import {
  InputGroup,
  InputGroupAddon,
  InputGroupInput,
} from '@/components/ui/input-group'
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemGroup,
  ItemMedia,
  ItemTitle,
} from '@/components/ui/item'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Skeleton } from '@/components/ui/skeleton'
import { Switch } from '@/components/ui/switch'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import {
  useCreateProviderConnection,
  useDeleteProviderConnection,
  usePatchProviderConnection,
  useReplaceProviderCredential,
  useRevokeProviderCredential,
  useStartProviderAction,
} from '@/hooks/use-provider-connections'
import { useSetProviderTargetPolicy } from '@/hooks/use-provider-target-policies'
import {
  subscribeToProviderAction,
  type CatalogTargetSummary,
  type ProviderConnectionCreate,
  type ProviderConnectionDetail,
  type ProviderSummaryView,
} from '@/lib/organization-ai-api'
import { cn } from '@/lib/cn'
import { notify } from '@/lib/notify'
import { errorMessage } from '@/lib/pdo-api'

const RUNTIME_PROFILE_BY_AUTH_METHOD: Readonly<Record<string, string>> = {
  'anthropic.claude-code-subscription': 'anthropic.claude-code-v1',
  'google.gemini-cli-subscription': 'google.gemini-cli-v1',
  'openai.codex-subscription': 'openai.codex-v1',
  'xai.supergrok-subscription': 'xai.supergrok-v1',
}

type ProviderGroup = {
  id: 'connected' | 'configured' | 'catalog'
  label: string
  providers: ProviderSummaryView[]
}

type CapabilityFilter = 'all' | 'llm' | 'stt' | 'tts'
type PolicyFilter = 'all' | 'enabled' | 'disabled'

function connectionKindForAuth(method: ProviderSummaryView['auth_methods'][number]) {
  const kind = method.connection_kinds[0]
  if (!kind) throw new Error('The provider did not report a connection kind.')
  return kind === 'api_key' ? 'api' : kind
}

function connectionStatusVariant(
  status: ProviderConnectionDetail['status'],
): 'default' | 'destructive' | 'secondary' {
  if (status === 'connected') return 'default'
  if (status === 'error' || status === 'revoked') return 'destructive'
  return 'secondary'
}

function providerState(provider: ProviderSummaryView) {
  if (provider.availability.connected) return 'Connected'
  if (provider.availability.configured) return 'Configured'
  return 'Catalog only'
}

function canStartVerification(connection: CatalogTargetSummary['connections'][number]) {
  if (!connection.enabled) return false
  if (connection.connection_kind === 'api' || connection.connection_kind === 'gateway') {
    return connection.secret_present && ['disconnected', 'connected', 'error'].includes(connection.status)
  }
  return connection.status === 'connected'
}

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

function ConnectionPanel({
  connection,
  organizationPublicId,
}: {
  connection: ProviderConnectionDetail
  organizationPublicId: string
}) {
  const patchConnection = usePatchProviderConnection(organizationPublicId)
  const deleteConnection = useDeleteProviderConnection(organizationPublicId)
  const startAction = useStartProviderAction(organizationPublicId)

  return (
    <div className="grid gap-4 py-4" data-connection-id={connection.public_id}>
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="truncate text-sm font-semibold">{connection.label}</h4>
            <Badge variant={connectionStatusVariant(connection.status)}>
              {connection.status.replaceAll('_', ' ')}
            </Badge>
            <Badge variant="outline">{connection.connection_kind.replaceAll('_', ' ')}</Badge>
          </div>
          <p className="mt-1 break-all font-mono text-[11px] text-muted-foreground">
            {connection.public_id}
          </p>
        </div>
        <div className="flex min-h-10 flex-wrap items-center gap-2">
          <div className="flex items-center gap-2 text-xs">
            <Switch
              aria-label={`${connection.enabled ? 'Disable' : 'Enable'} ${connection.label}`}
              checked={connection.enabled}
              disabled={patchConnection.isPending}
              onCheckedChange={async (enabled) => {
                try {
                  await patchConnection.mutateAsync({
                    publicId: connection.public_id,
                    input: { enabled, expected_version: connection.version },
                  })
                  notify.success(enabled ? 'Connection enabled.' : 'Connection disabled.')
                } catch (error) {
                  notify.error(errorMessage(error))
                }
              }}
            />
            Enabled
          </div>
          {connection.connection_kind === 'subscription_runtime' ? (
            <Button
              disabled={startAction.isPending}
              onClick={async () => {
                try {
                  const action = await startAction.mutateAsync({
                    publicId: connection.public_id,
                    input: { action: 'login', expected_version: connection.version },
                  })
                  notify.info(`Login action ${action.status}. Follow the attended runtime prompt.`)
                } catch (error) {
                  notify.error(errorMessage(error))
                }
              }}
              size="sm"
              type="button"
              variant="outline"
            >
              Connect runtime
            </Button>
          ) : null}
          <AlertDialog>
            <AlertDialogTrigger asChild>
              <Button aria-label={`Delete ${connection.label}`} size="icon-sm" type="button" variant="ghost">
                <Trash2 aria-hidden="true" />
              </Button>
            </AlertDialogTrigger>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>Delete {connection.label}?</AlertDialogTitle>
                <AlertDialogDescription>
                  PDO will refuse deletion while a Service Role or agent still references this connection.
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>Cancel</AlertDialogCancel>
                <AlertDialogAction
                  disabled={deleteConnection.isPending}
                  onClick={async () => {
                    try {
                      await deleteConnection.mutateAsync({
                        expectedVersion: connection.version,
                        publicId: connection.public_id,
                      })
                      notify.success('Connection deleted.')
                    } catch (error) {
                      notify.error(errorMessage(error))
                    }
                  }}
                  variant="destructive"
                >
                  Delete
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        </div>
      </div>

      <div className="flex flex-wrap gap-2 text-xs">
        {connection.capabilities.map((capability) => (
          <Badge key={capability} variant="outline">{capability.toUpperCase()}</Badge>
        ))}
        <Badge variant="outline">
          {connection.secret_present ? 'Credential stored' : 'Credential missing'}
        </Badge>
        <Badge variant="outline">
          {connection.verification_summary.runtime_passed ? 'Runtime verified' : 'Runtime not verified'}
        </Badge>
        {connection.capabilities.some((capability) => capability !== 'llm') ? (
          <Badge variant="outline">
            {connection.verification_summary.voice_passed ? 'Voice verified' : 'Voice not verified'}
          </Badge>
        ) : null}
      </div>

      {connection.last_error_code ? (
        <Alert variant="destructive">
          <AlertDescription>{connection.last_error_code}</AlertDescription>
        </Alert>
      ) : null}

      <CredentialEditor connection={connection} organizationPublicId={organizationPublicId} />
    </div>
  )
}

function CreateConnectionForm({
  onCancel,
  organizationPublicId,
  provider,
}: {
  onCancel: () => void
  organizationPublicId: string
  provider: ProviderSummaryView
}) {
  const [authMethodId, setAuthMethodId] = useState('')
  const [label, setLabel] = useState('')
  const createConnection = useCreateProviderConnection(organizationPublicId)
  const selectedAuth = provider.auth_methods.find((method) => method.auth_method_id === authMethodId)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!selectedAuth) return
    const runtimeProfileId = RUNTIME_PROFILE_BY_AUTH_METHOD[selectedAuth.auth_method_id]
    const input: ProviderConnectionCreate = {
      auth_method_id: selectedAuth.auth_method_id,
      capabilities: provider.capabilities,
      connection_kind: connectionKindForAuth(selectedAuth),
      enabled: false,
      label: label.trim(),
      provider_id: provider.provider_id,
      ...(runtimeProfileId ? { runtime_profile_id: runtimeProfileId } : {}),
    }
    try {
      await createConnection.mutateAsync(input)
      notify.success('Connection created. It remains disabled until configured and verified.')
      onCancel()
    } catch (error) {
      notify.error(errorMessage(error))
    }
  }

  return (
    <form className="grid gap-4 rounded-md bg-muted/45 p-4" onSubmit={submit}>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field>
          <FieldLabel htmlFor={`${provider.provider_id}-auth-method`}>Connection method</FieldLabel>
          <Select onValueChange={setAuthMethodId} value={authMethodId}>
            <SelectTrigger className="w-full" id={`${provider.provider_id}-auth-method`}>
              <SelectValue placeholder="Select method" />
            </SelectTrigger>
            <SelectContent>
              {provider.auth_methods.map((method) => (
                <SelectItem key={method.auth_method_id} value={method.auth_method_id}>
                  {method.connection_kinds[0]?.replaceAll('_', ' ')} · {method.auth_method_id}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <Field>
          <FieldLabel htmlFor={`${provider.provider_id}-connection-label`}>Label</FieldLabel>
          <InputGroup>
            <InputGroupInput
              id={`${provider.provider_id}-connection-label`}
              maxLength={120}
              onChange={(event) => setLabel(event.currentTarget.value)}
              placeholder="Work API or personal subscription"
              required
              value={label}
            />
          </InputGroup>
        </Field>
      </div>
      <div className="flex justify-end gap-2">
        <Button onClick={onCancel} type="button" variant="ghost">Cancel</Button>
        <Button disabled={!selectedAuth || !label.trim() || createConnection.isPending} type="submit">
          {createConnection.isPending ? 'Creating…' : 'Create disabled connection'}
        </Button>
      </div>
    </form>
  )
}

function ProviderNavigator({
  error,
  isLoading,
  onQueryChange,
  onSelect,
  providers,
  query,
  selectedProviderId,
}: {
  error: string | null
  isLoading: boolean
  onQueryChange: (query: string) => void
  onSelect: (providerId: string) => void
  providers: ProviderSummaryView[]
  query: string
  selectedProviderId: string | null
}) {
  const visibleProviders = useMemo(() => {
    const normalized = query.trim().toLocaleLowerCase()
    if (!normalized) return providers
    return providers.filter((provider) => (
      provider.display_name.toLocaleLowerCase().includes(normalized)
      || provider.provider_id.toLocaleLowerCase().includes(normalized)
      || provider.capabilities.some((capability) => capability.includes(normalized))
    ))
  }, [providers, query])

  const groups = useMemo<ProviderGroup[]>(() => [
    {
      id: 'connected',
      label: 'Connected',
      providers: visibleProviders.filter((provider) => provider.availability.connected),
    },
    {
      id: 'configured',
      label: 'Configured',
      providers: visibleProviders.filter((provider) => (
        provider.availability.configured && !provider.availability.connected
      )),
    },
    {
      id: 'catalog',
      label: 'Catalog only',
      providers: visibleProviders.filter((provider) => !provider.availability.configured),
    },
  ], [visibleProviders])

  return (
    <aside className="flex min-h-0 min-w-0 flex-col border-b border-border bg-sidebar/45 lg:border-r lg:border-b-0">
      <div className="shrink-0 border-b border-border px-3 py-3">
        <div className="mb-2 flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold">Providers</h2>
          <Badge variant="outline">{providers.length}</Badge>
        </div>
        <InputGroup className="h-9 bg-background">
          <InputGroupAddon><Search aria-hidden="true" /></InputGroupAddon>
          <InputGroupInput
            aria-label="Search providers"
            onChange={(event) => onQueryChange(event.currentTarget.value)}
            placeholder="Search"
            value={query}
          />
        </InputGroup>
      </div>

      <ScrollArea className="min-h-0 flex-1">
        <div className="p-2">
          {isLoading ? (
            <div className="grid gap-2 p-1" aria-label="Loading providers">
              {['one', 'two', 'three', 'four', 'five'].map((key) => (
                <Skeleton className="h-11 rounded-md" key={key} />
              ))}
            </div>
          ) : error ? (
            <Alert className="m-1" data-testid="provider-catalog-error" variant="destructive">
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          ) : visibleProviders.length === 0 ? (
            <Empty className="min-h-48 border-0 p-4">
              <EmptyHeader>
                <EmptyTitle>No providers found</EmptyTitle>
                <EmptyDescription>Change the search text to restore the full catalog.</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (
            <Accordion defaultValue={groups.map((group) => group.id)} multiple>
              {groups.map((group) => (
                <AccordionItem className="border-b-0" key={group.id} value={group.id}>
                  <AccordionTrigger className="px-2 py-2 text-[11px] uppercase tracking-[0.08em] hover:no-underline">
                    <span className="flex items-center gap-2">
                      {group.label}
                      <Badge variant="outline">{group.providers.length}</Badge>
                    </span>
                  </AccordionTrigger>
                  <AccordionContent className="pb-2">
                    <ItemGroup className="gap-0.5">
                      {group.providers.map((provider) => {
                        const active = provider.provider_id === selectedProviderId
                        return (
                          <Item
                            className="p-0"
                            data-provider-id={provider.provider_id}
                            key={provider.provider_id}
                            size="sm"
                          >
                            <Button
                              aria-pressed={active}
                              className={cn(
                                'h-auto min-h-11 w-full justify-start gap-2.5 px-2 py-2 text-left whitespace-normal',
                                active && 'bg-accent text-accent-foreground hover:bg-accent',
                              )}
                              onClick={() => onSelect(provider.provider_id)}
                              type="button"
                              variant="ghost"
                            >
                              <ItemMedia className="size-8 rounded-md border border-border bg-background text-[10px] font-semibold uppercase">
                                {provider.display_name.slice(0, 2)}
                              </ItemMedia>
                              <ItemContent className="min-w-0 gap-0.5 text-left">
                                <ItemTitle className="max-w-full truncate text-[13px]">
                                  {provider.display_name}
                                </ItemTitle>
                                <ItemDescription className="line-clamp-1 truncate font-mono text-[10px]">
                                  {provider.provider_id} · {provider.availability.connection_count} connection{provider.availability.connection_count === 1 ? '' : 's'}
                                </ItemDescription>
                              </ItemContent>
                              <ItemActions>
                                <span
                                  aria-label={providerState(provider)}
                                  className={cn(
                                    'size-2 rounded-full',
                                    provider.availability.connected
                                      ? 'bg-emerald-500'
                                      : provider.availability.configured
                                        ? 'bg-amber-500'
                                        : 'bg-muted-foreground/40',
                                  )}
                                  role="img"
                                />
                              </ItemActions>
                            </Button>
                          </Item>
                        )
                      })}
                    </ItemGroup>
                  </AccordionContent>
                </AccordionItem>
              ))}
            </Accordion>
          )}
        </div>
      </ScrollArea>
    </aside>
  )
}

function TargetRow({
  onOpen,
  onToggle,
  onVerify,
  policyPending,
  target,
  verificationPending,
}: {
  onOpen: (target: CatalogTargetSummary) => void
  onToggle: (target: CatalogTargetSummary, enabled: boolean) => void
  onVerify: (target: CatalogTargetSummary) => void
  policyPending: boolean
  target: CatalogTargetSummary
  verificationPending: boolean
}) {
  const enabled = target.policy?.enabled ?? false
  const connected = target.connections.some((connection) => connection.enabled && connection.status === 'connected')
  const verificationConnection = target.connections.find(
    (connection) => canStartVerification(connection) && connection.status === 'connected',
  ) ?? target.connections.find(canStartVerification)
  const verificationKind = target.target.capability !== 'llm' && target.readiness.runtime_verified
    ? 'voice'
    : 'runtime'

  return (
    <Item
      className="rounded-none border-b border-border/70 px-0 py-3 last:border-b-0"
      data-provider-target={target.target_fingerprint}
      size="default"
    >
      <ItemContent className="min-w-0 gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <ItemTitle className="max-w-full truncate text-[13px]">
            {targetDisplayName(target)}
          </ItemTitle>
          <Badge variant="outline">{target.target.capability.toUpperCase()}</Badge>
          <Badge variant={enabled ? 'secondary' : 'outline'}>{enabled ? 'Enabled' : 'Disabled'}</Badge>
        </div>
        <ItemDescription className="line-clamp-1 break-all font-mono text-[10px]">
          {targetTechnicalId(target.target)}
        </ItemDescription>
        <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-muted-foreground">
          <span>{target.packaged ? 'Packaged' : 'Adapter missing'}</span>
          <span>{connected ? 'Connected' : 'Not connected'}</span>
          <span>{target.readiness.runtime_verified ? 'Runtime verified' : 'Runtime not verified'}</span>
          {target.target.capability === 'llm' ? null : (
            <span>{target.readiness.voice_verified ? 'Voice verified' : 'Voice not verified'}</span>
          )}
        </div>
      </ItemContent>
      <ItemActions className="ml-auto flex-wrap justify-end">
        <Button
          disabled={!enabled || !verificationConnection || verificationPending}
          onClick={() => onVerify(target)}
          size="sm"
          type="button"
          variant="outline"
        >
          <TestTube2 aria-hidden="true" />
          {verificationKind === 'voice' ? 'Verify voice' : 'Verify runtime'}
        </Button>
        <Button onClick={() => onOpen(target)} size="sm" type="button" variant="ghost">
          Details
        </Button>
        <Switch
          aria-label={`${enabled ? 'Disable' : 'Enable'} ${targetDisplayName(target)}`}
          checked={enabled}
          disabled={!target.packaged || policyPending}
          onCheckedChange={(nextEnabled) => onToggle(target, nextEnabled)}
        />
      </ItemActions>
    </Item>
  )
}

function ProviderDetail({
  connections,
  connectionsError,
  connectionsLoading,
  onOpenTarget,
  organizationPublicId,
  provider,
  targets,
  targetsError,
  targetsLoading,
}: {
  connections: ProviderConnectionDetail[]
  connectionsError: string | null
  connectionsLoading: boolean
  onOpenTarget: (target: CatalogTargetSummary) => void
  organizationPublicId: string
  provider: ProviderSummaryView | null
  targets: CatalogTargetSummary[]
  targetsError: string | null
  targetsLoading: boolean
}) {
  const queryClient = useQueryClient()
  const [creating, setCreating] = useState(false)
  const [query, setQuery] = useState('')
  const [capability, setCapability] = useState<CapabilityFilter>('all')
  const [policy, setPolicy] = useState<PolicyFilter>('all')
  const [pendingTargetFingerprint, setPendingTargetFingerprint] = useState<string | null>(null)
  const [verifyingFingerprint, setVerifyingFingerprint] = useState<string | null>(null)
  const targetPolicy = useSetProviderTargetPolicy(organizationPublicId)
  const startAction = useStartProviderAction(organizationPublicId)

  useEffect(() => {
    setCreating(false)
    setQuery('')
    setCapability('all')
    setPolicy('all')
  }, [provider?.provider_id])

  const visibleTargets = useMemo(() => {
    const normalized = query.trim().toLocaleLowerCase()
    return targets.filter((target) => {
      if (capability !== 'all' && target.target.capability !== capability) return false
      const enabled = target.policy?.enabled ?? false
      if (policy === 'enabled' && !enabled) return false
      if (policy === 'disabled' && enabled) return false
      if (!normalized) return true
      return targetDisplayName(target).toLocaleLowerCase().includes(normalized)
        || targetTechnicalId(target.target).toLocaleLowerCase().includes(normalized)
    })
  }, [capability, policy, query, targets])

  if (!provider) {
    return (
      <main className="flex min-h-0 min-w-0 flex-1">
        <Empty>
          <EmptyHeader>
            <EmptyTitle>No provider selected</EmptyTitle>
            <EmptyDescription>Select a provider to inspect its connections and exact targets.</EmptyDescription>
          </EmptyHeader>
        </Empty>
      </main>
    )
  }

  async function toggleTarget(target: CatalogTargetSummary, enabled: boolean) {
    setPendingTargetFingerprint(target.target_fingerprint)
    try {
      await targetPolicy.mutateAsync({
        enabled,
        expected_version: target.policy?.version ?? 0,
        target: target.target,
      })
      notify.success(enabled ? 'Target enabled.' : 'Target disabled.')
    } catch (error) {
      notify.error(errorMessage(error))
    } finally {
      setPendingTargetFingerprint(null)
    }
  }

  async function verifyTarget(target: CatalogTargetSummary) {
    const connection = target.connections.find(
      (item) => canStartVerification(item) && item.status === 'connected',
    ) ?? target.connections.find(canStartVerification)
    if (!connection) return
    const verificationKind = target.target.capability !== 'llm' && target.readiness.runtime_verified
      ? 'voice'
      : 'runtime'
    const confirmed = window.confirm(
      `PDO will contact ${target.target.provider_id} to verify this exact ${target.target.capability.toUpperCase()} target. The provider may charge for this attended check. Continue?`,
    )
    if (!confirmed) return
    setVerifyingFingerprint(target.target_fingerprint)
    try {
      const action = await startAction.mutateAsync({
        publicId: connection.public_id,
        input: {
          action: 'verify',
          capability: target.target.capability,
          expected_version: connection.version,
          target: target.target,
          verification_kind: verificationKind,
        },
      })
      notify.info('Verification started. Readiness will update from the provider action stream.')
      const close = subscribeToProviderAction(
        organizationPublicId,
        action.action_public_id,
        {
          onError: () => {
            close()
            setVerifyingFingerprint(null)
          },
          onEvent: (event) => {
            if (!['succeeded', 'failed', 'cancelled'].includes(event.event_type)) return
            close()
            setVerifyingFingerprint(null)
            void queryClient.invalidateQueries({
              queryKey: ['organization-ai', organizationPublicId],
            })
            if (event.event_type === 'succeeded') notify.success('Verification passed.')
            else notify.error('Verification did not pass.')
          },
        },
      )
    } catch (error) {
      setVerifyingFingerprint(null)
      notify.error(errorMessage(error))
    }
  }

  return (
    <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
      <ScrollArea className="min-h-0 flex-1">
        <div className="space-y-6 p-4 sm:p-6">
          <section className="flex flex-col gap-3 border-b border-border pb-5 lg:flex-row lg:items-start lg:justify-between">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-lg font-semibold">{provider.display_name}</h2>
                <Badge variant={provider.availability.connected ? 'default' : 'outline'}>
                  {providerState(provider)}
                </Badge>
                {provider.capabilities.map((value) => (
                  <Badge key={value} variant="outline">{value.toUpperCase()}</Badge>
                ))}
              </div>
              <p className="mt-2 max-w-4xl text-sm leading-6 text-muted-foreground">
                Connections establish credential and runtime readiness. Exact target policy below determines which models PDO may use.
              </p>
              <p className="mt-1 font-mono text-[11px] text-muted-foreground">{provider.provider_id}</p>
            </div>
            {provider.documentation_url ? (
              <Button asChild size="sm" variant="outline">
                <a href={provider.documentation_url} rel="noreferrer" target="_blank">
                  Documentation <ExternalLink aria-hidden="true" />
                </a>
              </Button>
            ) : null}
          </section>

          <section aria-labelledby="provider-connections-title">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-semibold" id="provider-connections-title">Connections</h3>
                <p className="mt-1 text-xs text-muted-foreground">
                  Organization credentials and subscription runtimes for this provider.
                </p>
              </div>
              <Button onClick={() => setCreating((value) => !value)} size="sm" type="button">
                <Plus aria-hidden="true" /> New connection
              </Button>
            </div>

            {creating ? (
              <CreateConnectionForm
                onCancel={() => setCreating(false)}
                organizationPublicId={organizationPublicId}
                provider={provider}
              />
            ) : null}

            {connectionsLoading ? (
              <div className="mt-3 grid gap-2"><Skeleton className="h-24" /><Skeleton className="h-24" /></div>
            ) : connectionsError ? (
              <Alert className="mt-3" data-testid="provider-targets-error" variant="destructive">
                <AlertDescription>{connectionsError}</AlertDescription>
              </Alert>
            ) : connections.length === 0 ? (
              <Empty className="mt-3 min-h-28 border border-border/60 p-4">
                <EmptyHeader>
                  <EmptyTitle className="text-sm">No connection for {provider.display_name}</EmptyTitle>
                  <EmptyDescription>Create one, add its credential, then verify exact targets.</EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : (
              <Accordion
                className="mt-3"
                defaultValue={connections[0] ? [connections[0].public_id] : []}
              >
                {connections.map((connection) => (
                  <AccordionItem key={connection.public_id} value={connection.public_id}>
                    <AccordionTrigger className="py-3 hover:no-underline">
                      <span className="flex min-w-0 flex-wrap items-center gap-2">
                        <span className="truncate">{connection.label}</span>
                        <Badge variant={connectionStatusVariant(connection.status)}>
                          {connection.status.replaceAll('_', ' ')}
                        </Badge>
                      </span>
                    </AccordionTrigger>
                    <AccordionContent>
                      <ConnectionPanel connection={connection} organizationPublicId={organizationPublicId} />
                    </AccordionContent>
                  </AccordionItem>
                ))}
              </Accordion>
            )}
          </section>

          <section aria-labelledby="provider-targets-title">
            <div className="flex flex-col gap-3 border-b border-border pb-3 xl:flex-row xl:items-end xl:justify-between">
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-sm font-semibold" id="provider-targets-title">Models and speech targets</h3>
                  <Badge variant="outline">{targetsLoading ? '—' : targets.length}</Badge>
                  <Badge variant="outline">No pagination</Badge>
                </div>
                <p className="mt-1 text-xs text-muted-foreground">
                  The complete selected-provider list is loaded by default. Service Roles choose from enabled, ready targets.
                </p>
              </div>
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                <InputGroup className="h-9 min-w-0 sm:w-64">
                  <InputGroupAddon><Search aria-hidden="true" /></InputGroupAddon>
                  <InputGroupInput
                    aria-label="Search provider targets"
                    onChange={(event) => setQuery(event.currentTarget.value)}
                    placeholder="Search"
                    value={query}
                  />
                </InputGroup>
                <Select onValueChange={(value) => setPolicy(value as PolicyFilter)} value={policy}>
                  <SelectTrigger className="w-full sm:w-36"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">All policies</SelectItem>
                    <SelectItem value="enabled">Enabled</SelectItem>
                    <SelectItem value="disabled">Disabled</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>

            <Tabs className="mt-3" onValueChange={(value) => setCapability(value as CapabilityFilter)} value={capability}>
              <TabsList aria-label="Target capability" variant="line">
                <TabsTrigger value="all">All</TabsTrigger>
                {PROVIDER_CAPABILITIES.map((value) => (
                  <TabsTrigger key={value} value={value}>{value.toUpperCase()}</TabsTrigger>
                ))}
              </TabsList>
            </Tabs>

            {targetsLoading ? (
              <div className="mt-3 grid gap-2" aria-label="Loading provider targets">
                {['one', 'two', 'three', 'four'].map((key) => <Skeleton className="h-24" key={key} />)}
              </div>
            ) : targetsError ? (
              <Alert className="mt-3" variant="destructive">
                <ShieldAlert aria-hidden="true" />
                <AlertTitle>Could not load provider targets</AlertTitle>
                <AlertDescription>{targetsError}</AlertDescription>
              </Alert>
            ) : visibleTargets.length === 0 ? (
              <Empty className="mt-3 min-h-40">
                <EmptyHeader>
                  <EmptyTitle>No targets match</EmptyTitle>
                  <EmptyDescription>Change the capability, policy, or search filters.</EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : (
              <ItemGroup className="mt-3">
                {visibleTargets.map((target) => (
                  <TargetRow
                    key={target.target_fingerprint}
                    onOpen={onOpenTarget}
                    onToggle={(item, enabled) => void toggleTarget(item, enabled)}
                    onVerify={(item) => void verifyTarget(item)}
                    policyPending={pendingTargetFingerprint === target.target_fingerprint}
                    target={target}
                    verificationPending={verifyingFingerprint === target.target_fingerprint}
                  />
                ))}
              </ItemGroup>
            )}
          </section>
        </div>
      </ScrollArea>
    </main>
  )
}

function DetailFact({ label, value }: { label: string; value: string }) {
  return (
    <div className="grid gap-1 border-b border-border py-3 last:border-b-0 sm:grid-cols-[140px_1fr] sm:gap-4">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="break-words font-mono text-xs">{value}</dd>
    </div>
  )
}

export function AiCatalogSettings({ organizationPublicId }: { organizationPublicId: string }) {
  const [providerQuery, setProviderQuery] = useState('')
  const [selectedProviderId, setSelectedProviderId] = useState<string | null>(null)
  const [detailTarget, setDetailTarget] = useState<CatalogTargetSummary | null>(null)

  const providersQuery = useQuery({
    queryKey: ['organization-ai', organizationPublicId, 'complete-provider-catalog'],
    queryFn: () => listAllProviderCatalog(organizationPublicId),
    staleTime: 60_000,
  })
  const connectionsQuery = useQuery({
    queryKey: ['organization-ai', organizationPublicId, 'complete-provider-connections'],
    queryFn: () => listAllProviderConnections(organizationPublicId),
    staleTime: 30_000,
  })
  const providers = providersQuery.data ?? []
  const selectedProvider = providers.find((provider) => provider.provider_id === selectedProviderId)
    ?? providers[0]
    ?? null
  const resolvedProviderId = selectedProvider?.provider_id ?? null
  const targetsQuery = useQuery({
    queryKey: ['organization-ai', organizationPublicId, 'complete-provider-targets', resolvedProviderId],
    queryFn: () => listAllProviderTargets(organizationPublicId, resolvedProviderId!),
    enabled: Boolean(resolvedProviderId),
    staleTime: 30_000,
  })

  useEffect(() => {
    if (!resolvedProviderId || selectedProviderId === resolvedProviderId) return
    setSelectedProviderId(resolvedProviderId)
  }, [resolvedProviderId, selectedProviderId])

  useEffect(() => {
    setDetailTarget(null)
  }, [resolvedProviderId])

  const providerConnections = (connectionsQuery.data ?? []).filter(
    (connection) => connection.provider_id === resolvedProviderId,
  )
  const loadError = providersQuery.error ? errorMessage(providersQuery.error) : null

  return (
    <>
      <section className="flex h-full min-h-0 min-w-0 flex-1 flex-col overflow-hidden" data-testid="ai-catalog-settings">
        <AiConfigurationPageHeader
          description="Browse every provider and exact target in one place. Connection readiness, target policy, and Service Role use remain separate."
          title="Models & connections"
          trailing={(
            <>
            <Badge variant="outline">{providersQuery.isPending ? '—' : providers.length} providers</Badge>
            <Badge variant="outline">Complete provider list</Badge>
            </>
          )}
        />

        <div className="grid min-h-0 flex-1 grid-cols-1 grid-rows-[minmax(14rem,38vh)_minmax(0,1fr)] overflow-hidden lg:grid-cols-[18rem_minmax(0,1fr)] lg:grid-rows-1">
          <ProviderNavigator
            error={loadError}
            isLoading={providersQuery.isPending}
            onQueryChange={setProviderQuery}
            onSelect={setSelectedProviderId}
            providers={providers}
            query={providerQuery}
            selectedProviderId={resolvedProviderId}
          />
          <ProviderDetail
            connections={providerConnections}
            connectionsError={connectionsQuery.error ? errorMessage(connectionsQuery.error) : null}
            connectionsLoading={connectionsQuery.isPending}
            onOpenTarget={setDetailTarget}
            organizationPublicId={organizationPublicId}
            provider={selectedProvider}
            targets={targetsQuery.data ?? []}
            targetsError={targetsQuery.error ? errorMessage(targetsQuery.error) : null}
            targetsLoading={targetsQuery.isPending && Boolean(resolvedProviderId)}
          />
        </div>
      </section>

      <Sheet onOpenChange={(open) => !open && setDetailTarget(null)} open={detailTarget !== null}>
        <SheetContent className="w-full sm:max-w-xl">
          <SheetHeader>
            <SheetTitle>{detailTarget ? targetDisplayName(detailTarget) : 'Target details'}</SheetTitle>
            <SheetDescription>
              Catalog facts and exact policy state. Service Role assignment is configured separately.
            </SheetDescription>
          </SheetHeader>
          <ScrollArea className="min-h-0 flex-1 px-4 pb-4">
            <dl className="rounded-md border border-border px-3">
              <DetailFact label="Exact target" value={detailTarget ? targetTechnicalId(detailTarget.target) : '—'} />
              <DetailFact label="Capability" value={detailTarget?.target.capability.toUpperCase() ?? '—'} />
              <DetailFact label="Policy" value={detailTarget?.policy?.enabled ? 'Enabled' : 'Disabled'} />
              <DetailFact label="Packaged" value={detailTarget?.packaged ? 'Yes' : 'No'} />
              <DetailFact label="Runtime verified" value={detailTarget?.readiness.runtime_verified ? 'Yes' : 'No'} />
              <DetailFact label="Voice verified" value={detailTarget?.readiness.voice_verified ? 'Yes' : 'No'} />
              <DetailFact label="Descriptor revision" value={detailTarget?.descriptor_revision ?? '—'} />
              <DetailFact label="Fingerprint" value={detailTarget?.target_fingerprint ?? '—'} />
            </dl>
            <section className="mt-4">
              <h3 className="text-sm font-semibold">Catalog descriptor</h3>
              <pre className="mt-2 max-h-96 overflow-auto rounded-md bg-muted/45 p-3 text-xs leading-5">
                {JSON.stringify(detailTarget?.descriptor ?? {}, null, 2)}
              </pre>
            </section>
          </ScrollArea>
        </SheetContent>
      </Sheet>
    </>
  )
}
