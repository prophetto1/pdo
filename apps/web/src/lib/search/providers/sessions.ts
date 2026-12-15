import { IconMessage } from '@tabler/icons-react'

import { projectChatRoute } from '@/lib/app-routes'
import type { ConversationSummary } from '@/lib/home-start-api'
import type { WorkspaceSearchContext, WorkspaceSearchItem } from '@/lib/search/search-providers'

function sessionSearchItem(
  conversation: Pick<ConversationSummary, 'id' | 'title'>,
  organizationPublicId: string,
  projectPublicId: string,
): WorkspaceSearchItem {
  const title = conversation.title?.trim() || 'New Conversation'
  return {
    id: `session-${conversation.id}`,
    group: 'Sessions',
    label: title,
    subtitle: conversation.id,
    keywords: [title, conversation.id, 'session chat conversation workbench recent'].join(' '),
    icon: IconMessage,
    href: projectChatRoute({
      sessionHash: conversation.id,
      organizationPublicId,
      projectPublicId,
    }),
  }
}

export function buildSessionSearchItems(context: WorkspaceSearchContext): WorkspaceSearchItem[] {
  const organizationPublicId =
    context.account?.organization?.public_id ?? context.organizationPublicId
  const projectPublicId =
    context.account?.project?.project_id ?? context.projectPublicId

  const items: WorkspaceSearchItem[] = []
  const seen = new Set<string>()

  for (const conversation of context.recentConversations ?? []) {
    if (seen.has(conversation.id)) continue
    seen.add(conversation.id)
    items.push(sessionSearchItem(conversation, organizationPublicId, projectPublicId))
  }

  const sessionHash = context.account?.chat_session?.session_hash ?? null
  if (sessionHash && !seen.has(sessionHash)) {
    const title = context.account?.chat_session?.title?.trim() || 'Current chat session'
    items.push(sessionSearchItem(
      { id: sessionHash, title },
      organizationPublicId,
      projectPublicId,
    ))
  }

  return items
}
