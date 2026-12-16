import { create } from 'zustand'
import { useCallback } from 'react'

export type ChatDraftScope = {
  userId: string | null | undefined
  organizationPublicId: string | null | undefined
  projectPublicId: string | null | undefined
  sessionHash: string | null | undefined
  conversationId: string | null | undefined
  surface: string
}

export type ChatDraftUpdate = string | ((current: string) => string)
export type ChatReplyTarget = { messageId: number; sender: string }

type ChatDraftState = {
  drafts: Record<string, string>
  replies: Record<string, ChatReplyTarget>
  revisions: Record<string, number>
  sequence: number
  setDraftByKey: (key: string, update: ChatDraftUpdate) => void
  setReplyByKey: (key: string, target: ChatReplyTarget | null) => void
  clearDraftByKey: (key: string) => void
  reset: () => void
}

function chatDraftKey(scope: ChatDraftScope): string | null {
  const parts = [
    scope.userId,
    scope.organizationPublicId,
    scope.projectPublicId,
    scope.sessionHash,
    scope.conversationId,
    scope.surface,
  ].map((part) => part?.trim() ?? '')

  if (parts.some((part) => !part)) return null
  return JSON.stringify(parts)
}

const useChatDraftStore = create<ChatDraftState>((set) => ({
  drafts: {},
  replies: {},
  revisions: {},
  sequence: 0,
  setDraftByKey: (key, update) => {
    set((state) => {
      const nextValue = typeof update === 'function'
        ? update(state.drafts[key] ?? '')
        : update
      const drafts = { ...state.drafts }
      if (nextValue) {
        drafts[key] = nextValue
      } else {
        delete drafts[key]
      }
      const revision = state.sequence + 1
      return { drafts, revisions: { ...state.revisions, [key]: revision }, sequence: revision }
    })
  },
  setReplyByKey: (key, target) => {
    set((state) => {
      const replies = { ...state.replies }
      if (target) replies[key] = { ...target }
      else delete replies[key]
      const revision = state.sequence + 1
      return { replies, revisions: { ...state.revisions, [key]: revision }, sequence: revision }
    })
  },
  clearDraftByKey: (key) => {
    set((state) => {
      const drafts = { ...state.drafts }
      const replies = { ...state.replies }
      delete drafts[key]
      delete replies[key]
      const revision = state.sequence + 1
      return { drafts, replies, revisions: { ...state.revisions, [key]: revision }, sequence: revision }
    })
  },
  reset: () => set((state) => ({ drafts: {}, replies: {}, revisions: {}, sequence: state.sequence + 1 })),
}))

export function useChatDraft(scope: ChatDraftScope) {
  const key = chatDraftKey(scope)
  const draft = useChatDraftStore((state) => (
    key ? state.drafts[key] ?? '' : ''
  ))
  const draftRevision = useChatDraftStore((state) => key ? state.revisions[key] ?? 0 : 0)
  const replyTarget = useChatDraftStore((state) => key ? state.replies[key] ?? null : null)
  const setDraftByKey = useChatDraftStore((state) => state.setDraftByKey)
  const clearDraftByKey = useChatDraftStore((state) => state.clearDraftByKey)
  const setReplyByKey = useChatDraftStore((state) => state.setReplyByKey)
  const setDraft = useCallback((update: ChatDraftUpdate) => {
    if (key) setDraftByKey(key, update)
  }, [key, setDraftByKey])
  const clearDraft = useCallback(() => {
    if (key) clearDraftByKey(key)
  }, [clearDraftByKey, key])
  const setReplyTarget = useCallback((target: ChatReplyTarget | null) => {
    if (key) setReplyByKey(key, target)
  }, [key, setReplyByKey])

  return { clearDraft, draft, draftRevision, replyTarget, setDraft, setReplyTarget }
}

export function getChatReplyTarget(scope: ChatDraftScope): ChatReplyTarget | null {
  const key = chatDraftKey(scope)
  const target = key ? useChatDraftStore.getState().replies[key] : undefined
  return target ? { ...target } : null
}

export function getChatDraft(scope: ChatDraftScope) {
  const key = chatDraftKey(scope)
  return key ? useChatDraftStore.getState().drafts[key] ?? '' : ''
}

export function setChatDraft(scope: ChatDraftScope, update: ChatDraftUpdate) {
  const key = chatDraftKey(scope)
  if (key) useChatDraftStore.getState().setDraftByKey(key, update)
}

export function clearChatDraft(scope: ChatDraftScope) {
  const key = chatDraftKey(scope)
  if (key) useChatDraftStore.getState().clearDraftByKey(key)
}

export function resetChatDraftStore() {
  useChatDraftStore.getState().reset()
}

export function getDraftSnapshot(scope: ChatDraftScope) {
  const key = chatDraftKey(scope)
  const state = useChatDraftStore.getState()
  return { text: key ? state.drafts[key] ?? '' : '', revision: key ? state.revisions[key] ?? 0 : 0 }
}

/** User changes to Plan/recipients are submission edits even with identical text. */
export function bumpChatDraftRevision(scope: ChatDraftScope) {
  setChatDraft(scope, current => current)
}

export function clearDraftIfRevision(scope: ChatDraftScope, expectedRevision: number): boolean {
  const key = chatDraftKey(scope)
  if (!key || (useChatDraftStore.getState().revisions[key] ?? 0) !== expectedRevision) return false
  useChatDraftStore.getState().clearDraftByKey(key)
  return true
}
