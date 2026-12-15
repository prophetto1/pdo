import type { QueryClient, QueryKey } from '@tanstack/react-query'

import type { ConversationSummary, PageResult } from '@/lib/home-start-api'

export type ConversationTitleCacheSnapshot = {
  conversation: ConversationSummary | undefined
  recentPages: Array<{
    queryKey: QueryKey
    data: PageResult<ConversationSummary> | undefined
  }>
}

export type ConversationTitleScope = {
  organizationPublicId: string
  projectPublicId: string
}

function conversationQueryKey(scope: ConversationTitleScope, sessionHash: string) {
  return [
    'conversation',
    scope.organizationPublicId,
    scope.projectPublicId,
    sessionHash,
  ] as const
}

function recentConversationsQueryKey(scope: ConversationTitleScope) {
  return [
    'home-start',
    'recent-conversations',
    scope.organizationPublicId,
    scope.projectPublicId,
  ] as const
}

function updateConversationTitle(
  conversation: ConversationSummary,
  title: string,
  updatedAt: string,
): ConversationSummary {
  return {
    ...conversation,
    title,
    updated_at: updatedAt,
  }
}

export function applyOptimisticConversationTitle(
  queryClient: QueryClient,
  scope: ConversationTitleScope,
  sessionHash: string,
  title: string,
): ConversationTitleCacheSnapshot {
  const conversationKey = conversationQueryKey(scope, sessionHash)
  const updatedAt = new Date().toISOString()
  const conversation = queryClient.getQueryData<ConversationSummary>(conversationKey)
  const recentPages = queryClient.getQueriesData<PageResult<ConversationSummary>>({
    queryKey: recentConversationsQueryKey(scope),
  })

  if (conversation) {
    queryClient.setQueryData<ConversationSummary>(
      conversationKey,
      updateConversationTitle(conversation, title, updatedAt),
    )
  }

  for (const [queryKey, data] of recentPages) {
    if (!data) continue
    queryClient.setQueryData<PageResult<ConversationSummary>>(queryKey, {
      ...data,
      items: data.items.map((item) =>
        item.id === sessionHash ? updateConversationTitle(item, title, updatedAt) : item,
      ),
    })
  }

  return {
    conversation,
    recentPages: recentPages.map(([queryKey, data]) => ({ queryKey, data })),
  }
}

export function restoreConversationTitleSnapshot(
  queryClient: QueryClient,
  scope: ConversationTitleScope,
  sessionHash: string,
  snapshot: ConversationTitleCacheSnapshot | undefined,
) {
  if (!snapshot) return
  queryClient.setQueryData(conversationQueryKey(scope, sessionHash), snapshot.conversation)
  for (const page of snapshot.recentPages) {
    queryClient.setQueryData(page.queryKey, page.data)
  }
}
