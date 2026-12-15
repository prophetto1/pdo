import { ArrowRight, Cpu, RefreshCcw } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select'
import {
  listAgentDefinitions,
  listAgentRuntimeBindingCandidates,
  updateAgentRuntimeBinding,
  type AgentDefinition,
  type AgentRuntimeBindingCandidate,
} from '@/lib/agent-definitions-api'
import { notify } from '@/lib/notify'
import { errorMessage } from '@/lib/pdo-api'
import { QUERY_KEYS } from '@/lib/query-policy'
import {
  getRoomInvocationOptions,
  roomInvocationOptionsQueryKey,
} from '@/lib/room-agents-api'

function bindingLabel(binding: {
  model?: string | null
  provider?: string | null
  variant_id?: string | null
} | null | undefined) {
  if (!binding?.provider || !binding.model) return 'No active provider session'
  return `${binding.provider} / ${binding.model}${binding.variant_id ? ` / ${binding.variant_id}` : ''}`
}

function candidateMatchesDefinition(
  candidate: AgentRuntimeBindingCandidate,
  definition: AgentDefinition,
) {
  const candidateHarness = candidate.harness_id === 'provider-chat'
    ? 'direct'
    : candidate.harness_id
  const definitionHarness = definition.harness_id === 'provider-chat'
    ? 'direct'
    : definition.harness_id
  return candidate.provider === definition.provider
    && candidate.connection_id === definition.connection_id
    && candidate.model === definition.model
    && (candidate.variant_id ?? '') === (definition.variant_id ?? '')
    && candidateHarness === definitionHarness
}

export function WorkbenchRuntimeBinding({
  organizationPublicId,
  projectPublicId,
  sessionHash,
}: {
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
}) {
  const queryClient = useQueryClient()
  const definitions = useQuery({
    queryKey: QUERY_KEYS.agentDefinitions.list(organizationPublicId, projectPublicId),
    queryFn: () => listAgentDefinitions(organizationPublicId, projectPublicId),
    enabled: Boolean(organizationPublicId && projectPublicId),
    staleTime: 60_000,
  })
  const candidates = useQuery({
    queryKey: QUERY_KEYS.agentDefinitions.runtimeBindingCandidates(
      organizationPublicId,
      projectPublicId,
    ),
    queryFn: () => listAgentRuntimeBindingCandidates(organizationPublicId, projectPublicId),
    enabled: Boolean(organizationPublicId && projectPublicId),
    staleTime: 30_000,
  })
  const runtimes = useQuery({
    queryKey: roomInvocationOptionsQueryKey({
      organizationPublicId,
      projectPublicId,
      sessionHash,
    }),
    queryFn: () => getRoomInvocationOptions({
      organizationPublicId,
      projectPublicId,
      sessionHash,
    }),
    enabled: Boolean(organizationPublicId && projectPublicId && sessionHash),
    staleTime: Number.POSITIVE_INFINITY,
    refetchOnWindowFocus: false,
  })
  const [definitionId, setDefinitionId] = useState('')
  const [candidateId, setCandidateId] = useState('')
  const definitionItems = definitions.data?.items ?? []

  useEffect(() => {
    if (definitionItems.some((definition) => definition.public_id === definitionId)) return
    const onlineActorIds = new Set(
      (runtimes.data?.runtime_sessions ?? [])
        .filter((runtime) => runtime.status === 'online')
        .map((runtime) => runtime.actor_id),
    )
    const preferred = definitionItems.find(
      (definition) => onlineActorIds.has(definition.public_id),
    ) ?? definitionItems.find(
      (definition) => definition.lifecycle_state === 'published',
    ) ?? definitionItems[0]
    setDefinitionId(preferred?.public_id ?? '')
  }, [definitionId, definitionItems, runtimes.data?.runtime_sessions])

  const definition = definitionItems.find(
    (candidate) => candidate.public_id === definitionId,
  ) ?? null
  const candidateItems = candidates.data?.items ?? []

  useEffect(() => {
    if (!definition) {
      setCandidateId('')
      return
    }
    const current = candidateItems.find(
      (candidate) => candidateMatchesDefinition(candidate, definition),
    )
    setCandidateId(current?.candidate_id ?? '')
  }, [candidateItems, definition])

  const selectedCandidate = candidateItems.find(
    (candidate) => candidate.candidate_id === candidateId,
  ) ?? null
  const activeRuntime = useMemo(
    () => (runtimes.data?.runtime_sessions ?? []).find(
      (runtime) => runtime.actor_id === definition?.public_id
        && runtime.harness_profile_id === definition?.harness_id
        && runtime.status === 'online',
    ) ?? null,
    [definition?.public_id, definition?.harness_id, runtimes.data?.runtime_sessions],
  )

  const update = useMutation({
    mutationFn: async () => {
      if (!definition || !selectedCandidate) {
        throw new Error('Select a persisted agent and one server-resolved target.')
      }
      return updateAgentRuntimeBinding(
        organizationPublicId,
        projectPublicId,
        definition.public_id,
        {
          expected_manifest_sha256: definition.manifest_sha256,
          provider: selectedCandidate.provider,
          connection_id: selectedCandidate.connection_id,
          model: selectedCandidate.model,
          variant_id: selectedCandidate.variant_id ?? null,
          harness_id: selectedCandidate.harness_id,
        },
      )
    },
    onSuccess: async () => {
      await queryClient.invalidateQueries({
        queryKey: QUERY_KEYS.agentDefinitions.list(organizationPublicId, projectPublicId),
      })
      notify.success('Runtime binding saved for the next launch.')
    },
  })

  if (!definitions.isLoading && definitionItems.length === 0) {
    return (
      <div className="rounded-lg border border-dashed border-border/70 px-3 py-2.5 text-xs text-muted-foreground">
        Create a repository agent before assigning a provider runtime.
      </div>
    )
  }

  const activeLabel = bindingLabel(activeRuntime?.active_runtime_binding)
  const pendingLabel = bindingLabel(definition)
  const activeDiffers = Boolean(
    activeRuntime?.active_runtime_binding
    && definition
    && (
      activeRuntime.active_runtime_binding.provider !== definition.provider
      || activeRuntime.active_runtime_binding.model !== definition.model
      || (activeRuntime.active_runtime_binding.variant_id ?? '') !== (definition.variant_id ?? '')
    ),
  )
  const selectionChanged = Boolean(
    definition
    && selectedCandidate
    && !candidateMatchesDefinition(selectedCandidate, definition),
  )

  return (
    <section
      aria-label="Agent runtime binding"
      className="grid gap-3 rounded-lg border border-border/70 bg-background/55 p-3"
      data-active-runtime-target={activeLabel}
      data-next-launch-target={pendingLabel}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <Cpu aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0">
            <p className="truncate text-xs font-semibold">
              {definition ? `@${definition.public_id}` : 'Runtime binding'}
            </p>
            <p className="text-[11px] text-muted-foreground">
              Server-resolved target for this persisted agent
            </p>
          </div>
        </div>
        <Badge variant={activeDiffers ? 'secondary' : 'outline'}>
          {!activeRuntime ? 'Next launch' : activeDiffers ? 'Change pending' : 'Current'}
        </Badge>
      </div>

      <div className="grid gap-2 text-xs sm:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] sm:items-center">
        <div className="min-w-0 rounded-md border border-border/60 px-2.5 py-2">
          <span className="block text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
            Active session
          </span>
          <span className="mt-0.5 block truncate font-medium">{activeLabel}</span>
        </div>
        <ArrowRight aria-hidden="true" className="hidden size-3.5 text-muted-foreground sm:block" />
        <div className="min-w-0 rounded-md border border-border/60 px-2.5 py-2">
          <span className="block text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
            Next launch
          </span>
          <span className="mt-0.5 block truncate font-medium">{pendingLabel}</span>
        </div>
      </div>

      <div className="grid gap-2 md:grid-cols-[minmax(10rem,0.7fr)_minmax(14rem,1.6fr)_auto]">
        <label className="grid gap-1 text-[11px] text-muted-foreground">
          Agent
          <NativeSelect
            aria-label="Persisted agent"
            className="h-8 text-xs"
            disabled={definitions.isLoading || update.isPending}
            onChange={(event) => setDefinitionId(event.currentTarget.value)}
            value={definition?.public_id ?? ''}
          >
            {definitionItems.map((item) => (
              <NativeSelectOption key={item.public_id} value={item.public_id}>
                {item.label || item.public_id}
              </NativeSelectOption>
            ))}
          </NativeSelect>
        </label>
        <label className="grid gap-1 text-[11px] text-muted-foreground">
          Executable target
          <NativeSelect
            aria-label="Server-resolved next-launch target"
            className="h-8 text-xs"
            disabled={candidateItems.length === 0 || update.isPending}
            onChange={(event) => setCandidateId(event.currentTarget.value)}
            value={candidateId}
          >
            {candidateItems.length === 0 ? (
              <NativeSelectOption value="">No verified target available</NativeSelectOption>
            ) : null}
            {candidateItems.map((candidate) => (
              <NativeSelectOption key={candidate.candidate_id} value={candidate.candidate_id}>
                {candidate.label}
              </NativeSelectOption>
            ))}
          </NativeSelect>
        </label>
        <Button
          className="self-end"
          disabled={!definition || !selectedCandidate || !selectionChanged || update.isPending}
          onClick={() => update.mutate()}
          size="sm"
          type="button"
          variant="outline"
        >
          <RefreshCcw className="size-3.5" />
          {update.isPending ? 'Saving…' : selectionChanged ? 'Use next launch' : 'Binding saved'}
        </Button>
      </div>

      {selectedCandidate ? (
        <p className="truncate text-[10px] text-muted-foreground">
          {selectedCandidate.adapter_id} / {selectedCandidate.connection_kind} /{' '}
          {selectedCandidate.runtime_revision}
        </p>
      ) : null}

      {candidates.isError || definitions.isError || runtimes.isError || update.isError ? (
        <p className="text-xs text-destructive">
          {errorMessage(update.error ?? candidates.error ?? definitions.error ?? runtimes.error)}
        </p>
      ) : null}
    </section>
  )
}
