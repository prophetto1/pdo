import { requireAttachedProjectRoom } from '@/lib/projects-client'
import { type ProjectSessionChatScope } from '@/lib/session-chats-api'
import { setUserActiveContext, type UserAccount } from '@/lib/user-api'

export async function activateProjectSession(input: ProjectSessionChatScope & {
  chatHash?: string
  signal?: AbortSignal
}) {
  const { organizationPublicId, projectPublicId, sessionHash, signal } = input
  signal?.throwIfAborted()
  await requireAttachedProjectRoom(organizationPublicId, projectPublicId, sessionHash)
  signal?.throwIfAborted()
  const account = await setUserActiveContext(input)
  signal?.throwIfAborted()
  return account
}

export function isActiveProjectChat(
  account: UserAccount | undefined,
  scope: ProjectSessionChatScope & { chatHash: string },
) {
  return account?.organization?.public_id === scope.organizationPublicId
    && account.project?.project_id === scope.projectPublicId
    && account.chat_session?.project_id === scope.projectPublicId
    && account.chat_session.session_hash === scope.sessionHash
    && account.chat_session.chat_hash === scope.chatHash
}
