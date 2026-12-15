import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router'

import { projectChatRoute } from '@/lib/app-routes'
import { PdoApiError } from '@/lib/pdo-api'
import { QUERY_KEYS } from '@/lib/query-policy'
import {
  createConversation,
  type ConversationSummary,
  type ProjectApiScope,
} from '@/lib/home-start-api'

function conversationPath(
  response: {
    url?: string
    conversation_id?: string
    conversation?: ConversationSummary
  },
  scope: ProjectApiScope,
): string | null {
  const conversation = response.conversation
  if (conversation?.url?.trim()) return conversation.url.trim()
  if (response.url?.trim()) return response.url.trim()

  const { organizationPublicId, projectPublicId } = scope
  const sessionHash =
    conversation?.id?.trim()
    || response.conversation_id?.trim()
    || ''

  if (organizationPublicId && projectPublicId && sessionHash) {
    return projectChatRoute({
      organizationPublicId,
      projectPublicId,
      sessionHash,
    })
  }
  return null
}

export function useCreateChatSession() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ organizationPublicId, projectPublicId }: ProjectApiScope) =>
      createConversation({
        organization_public_id: organizationPublicId,
        project_id: projectPublicId,
        require_project_binding: true,
      }),
    onError: (error, scope) => {
      if (error instanceof PdoApiError && (error.status === 404 || error.status === 409)) {
        void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.organization.projects(scope.organizationPublicId) })
      }
    },
    onSuccess: async (response, scope) => {
      const { organizationPublicId, projectPublicId } = scope
      const recent = ['home-start', 'recent-conversations']
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: [...recent, organizationPublicId, projectPublicId] }),
        queryClient.invalidateQueries({ queryKey: [...recent, 'search', organizationPublicId, projectPublicId] }),
        queryClient.invalidateQueries({ queryKey: ['project-threads', organizationPublicId, projectPublicId] }),
      ])
      const nextPath = conversationPath(response, scope)
      if (nextPath) navigate(nextPath)
    },
  })
}
