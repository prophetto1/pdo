import { pdoJson } from '@/lib/pdo-api'

export type ProjectSessionChatScope = {
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
}

export type ProjectSessionChat = {
  archivedAt: string | null
  chatHash: string
  hasUnread: boolean
  isMain: boolean
  isOpen: boolean
  position: number
  sessionHash: string
  status: string
  title: string
}

export type ProjectSessionChats = {
  items: ProjectSessionChat[]
  openChatHashes: string[] | null
}

export function firstOpenProjectSessionChat(chats: readonly ProjectSessionChat[] | undefined) {
  return chats?.filter((chat) => !chat.archivedAt && chat.isOpen)
    .sort((left, right) => left.position - right.position)[0]
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function requiredScopeValue(value: string, label: string) {
  const normalized = value.trim()
  if (!normalized) throw new Error(`${label} is required for session chat APIs.`)
  return normalized
}

function sessionChatsPath(scope: ProjectSessionChatScope) {
  const organizationPublicId = requiredScopeValue(
    scope.organizationPublicId,
    'organizationPublicId',
  )
  const projectPublicId = requiredScopeValue(scope.projectPublicId, 'projectPublicId')
  const sessionHash = requiredScopeValue(scope.sessionHash, 'sessionHash')
  return `/api/o/${encodeURIComponent(organizationPublicId)}`
    + `/projects/${encodeURIComponent(projectPublicId)}`
    + `/sessions/${encodeURIComponent(sessionHash)}/chats`
}

function normalizeChat(
  value: unknown,
  expectedSessionHash: string,
): ProjectSessionChat {
  if (!isRecord(value)) throw new Error('Session chat response is invalid.')

  const chatHash = typeof value.chat_hash === 'string' ? value.chat_hash.trim() : ''
  if (!chatHash) throw new Error('Session chat response is missing chat_hash.')

  const responseSessionHash = typeof value.session_hash === 'string'
    ? value.session_hash.trim()
    : ''
  if (!responseSessionHash) {
    throw new Error(`Chat ${chatHash} is missing its parent session ID.`)
  }
  if (responseSessionHash !== expectedSessionHash) {
    throw new Error(`Chat ${chatHash} does not belong to session ${expectedSessionHash}.`)
  }
  const title = typeof value.title === 'string' ? value.title.trim() : ''
  if (!title) throw new Error(`Chat ${chatHash} is missing its persisted title.`)

  return {
    archivedAt: typeof value.archived_at === 'string' ? value.archived_at : null,
    chatHash,
    hasUnread: value.has_unread === true,
    isMain: value.is_main === true,
    isOpen: value.is_open === true,
    position: typeof value.position === 'number' && Number.isFinite(value.position)
      ? value.position
      : 0,
    sessionHash: responseSessionHash,
    status: typeof value.status === 'string' ? value.status : 'active',
    title,
  }
}

export function projectSessionChatsQueryKey(scope: ProjectSessionChatScope) {
  return [
    'project-session-chats',
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
  ] as const
}

function normalizeChatsPayload(
  payload: unknown,
  sessionHash: string,
): ProjectSessionChats {
  const rawItems = Array.isArray(payload)
    ? payload
    : isRecord(payload) && Array.isArray(payload.items)
      ? payload.items
      : null
  if (!rawItems) throw new Error('Session chats response is missing items.')

  const items = rawItems.map((item) => normalizeChat(item, sessionHash))
  const rawOpenChatHashes = isRecord(payload) ? payload.open_chat_hashes : null
  const openChatHashes = Array.isArray(rawOpenChatHashes)
    ? rawOpenChatHashes.map((value) => {
        if (typeof value !== 'string' || !value.trim()) {
          throw new Error('Session chats response contains an invalid open chat ID.')
        }
        return value.trim()
      })
    : null

  const knownHashes = new Set(items.map((chat) => chat.chatHash))
  if (openChatHashes?.some((chatHash) => !knownHashes.has(chatHash))) {
    throw new Error('Session chats response contains an open chat outside the session catalog.')
  }

  return { items, openChatHashes }
}

export async function listProjectSessionChats(
  scope: ProjectSessionChatScope,
): Promise<ProjectSessionChats> {
  const sessionHash = requiredScopeValue(scope.sessionHash, 'sessionHash')
  const payload = await pdoJson<unknown>(sessionChatsPath(scope))
  return normalizeChatsPayload(payload, sessionHash)
}

export async function createProjectSessionChat(
  scope: ProjectSessionChatScope,
): Promise<ProjectSessionChat> {
  const sessionHash = requiredScopeValue(scope.sessionHash, 'sessionHash')
  const payload = await pdoJson<unknown>(sessionChatsPath(scope), {
    method: 'POST',
    body: JSON.stringify({}),
  })
  const rawChat = isRecord(payload) && isRecord(payload.chat) ? payload.chat : payload
  return normalizeChat(rawChat, sessionHash)
}

export async function updateProjectSessionChat(
  scope: ProjectSessionChatScope,
  chatHash: string,
  change: { isOpen?: boolean; title?: string },
): Promise<ProjectSessionChat> {
  const sessionHash = requiredScopeValue(scope.sessionHash, 'sessionHash')
  const normalizedChatHash = requiredScopeValue(chatHash, 'chatHash')
  if (change.isOpen === undefined && change.title === undefined) {
    throw new Error('A chat title or open state is required.')
  }
  const payload = await pdoJson<unknown>(
    `${sessionChatsPath(scope)}/${encodeURIComponent(normalizedChatHash)}`,
    {
      method: 'PATCH',
      body: JSON.stringify({
        ...(change.isOpen !== undefined ? { is_open: change.isOpen } : {}),
        ...(change.title !== undefined ? { title: change.title } : {}),
      }),
    },
  )
  return normalizeChat(payload, sessionHash)
}

export async function reorderProjectSessionChats(
  scope: ProjectSessionChatScope,
  chatHashes: string[],
): Promise<ProjectSessionChats> {
  const sessionHash = requiredScopeValue(scope.sessionHash, 'sessionHash')
  const normalizedHashes = chatHashes.map((chatHash) => requiredScopeValue(
    chatHash,
    'chatHash',
  ))
  if (
    normalizedHashes.length === 0
    || normalizedHashes.length > 4
    || new Set(normalizedHashes).size !== normalizedHashes.length
  ) {
    throw new Error('Chat order must contain one to four unique chat IDs.')
  }
  const payload = await pdoJson<unknown>(`${sessionChatsPath(scope)}/order`, {
    method: 'PUT',
    body: JSON.stringify({ chat_hashes: normalizedHashes }),
  })
  return normalizeChatsPayload(payload, sessionHash)
}
