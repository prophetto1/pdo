import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'

import {
  createAgentDefinition,
  type AgentDefinition,
} from '@/lib/agent-definitions-api'
import { QUERY_KEYS } from '@/lib/query-policy'
import { executionSelectionForSubmit, type ExecutionOptionsPage, type PilotPresetId } from '@/lib/agent-execution-option-state'
import { PdoApiError } from '@/lib/pdo-api'
import { defaultAgentCreationDraft, type AgentCreationDraft } from '@/lib/workbench-view-state'

export { generatedProjectAgentName } from '@/lib/project-agent-name'

export type ProjectAgentDraft = AgentCreationDraft & { description?: string }

export function defaultProjectAgentDraft(): ProjectAgentDraft {
  return defaultAgentCreationDraft()
}

/** A lost/invalid success or server response cannot safely repeat a non-idempotent create. */
export function agentCreationOutcomeUnknown(error: unknown) {
  return !(error instanceof PdoApiError && error.status >= 400 && error.status < 500)
}

export function useCreateProjectAgent({
  onCreated,
  onError,
  organizationPublicId,
  projectPublicId,
}: {
  onCreated?: (agent: AgentDefinition) => void | Promise<void>
  onError?: (error: unknown) => void
  organizationPublicId: string
  projectPublicId: string
}) {
  const queryClient = useQueryClient()
  const lifetime = useRef(0)
  useEffect(() => { lifetime.current += 1; return () => { lifetime.current += 1 } }, [])

  return useMutation({
    retry: false,
    onMutate: () => lifetime.current,
    mutationFn: async ({ draft, snapshot, setupPresetId }: {
      draft: ProjectAgentDraft
      snapshot: ExecutionOptionsPage
      setupPresetId?: PilotPresetId
    }) => {
      const capturedLifetime = lifetime.current
      const selection = executionSelectionForSubmit(draft, snapshot)
      if (!selection.ok) throw new PdoApiError('Confirm a current execution option before creating the agent.', 409, 'execution_options.selection_changed')
      const agent = await createAgentDefinition({
        organization_public_id: organizationPublicId,
        project_public_id: projectPublicId,
        name: draft.name,
        label: draft.label.trim(),
        role: draft.role,
        ...selection.binding,
        instruction: draft.instruction.trim(),
        description: setupPresetId ? draft.description?.trim() : undefined,
        setup_preset_id: setupPresetId,
      })
      if (setupPresetId && (
        !agent?.public_id || agent.id !== agent.public_id || agent.organization_public_id !== organizationPublicId
        || agent.project_id !== projectPublicId || agent.name !== draft.name
      )) {
        throw new Error('The create response did not identify the new project agent.')
      }
      return { agent, capturedLifetime }
    },
    onSuccess: async ({ agent, capturedLifetime }) => {
      if (capturedLifetime !== lifetime.current) return
      await Promise.all([
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.agentDefinitions.list(
            organizationPublicId,
            projectPublicId,
          ),
        }),
        queryClient.invalidateQueries({
          queryKey: QUERY_KEYS.projectCustomizations.index(
            organizationPublicId,
            projectPublicId,
          ),
        }),
        ...(
          [
            'agents',
            'skills',
            'instructions',
            'memory',
            'tools',
            'harness',
          ] as const
        ).map((section) =>
          queryClient.invalidateQueries({
            queryKey: QUERY_KEYS.projectCustomizations.section(
              organizationPublicId,
              projectPublicId,
              section,
            ),
          }),
        ),
        queryClient.invalidateQueries({
          queryKey: [
            'room-invocation-options',
            organizationPublicId,
            projectPublicId,
          ],
        }),
      ])
      if (capturedLifetime === lifetime.current) await onCreated?.(agent)
    },
    onError: (error, _variables, capturedLifetime) => {
      if (capturedLifetime === lifetime.current) onError?.(error)
    },
  })
}
