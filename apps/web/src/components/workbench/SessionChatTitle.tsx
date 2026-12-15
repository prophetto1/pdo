'use client'

import { useMutation, useQueryClient } from '@tanstack/react-query'
import { createPortal } from 'react-dom'
import { useEffect, useId, useRef, useState, type ReactNode, type RefObject } from 'react'
import { QUERY_KEYS } from '@/lib/query-policy'
import type { UserAccount } from '@/lib/user-api'

import {
  projectSessionChatsQueryKey,
  type ProjectSessionChat,
  type ProjectSessionChatScope,
  type ProjectSessionChats,
  updateProjectSessionChat,
} from '@/lib/session-chats-api'

export type ChatTitleTrigger = {
  beginRename: () => void
  editing: boolean
  pending: boolean
  triggerRef: RefObject<HTMLButtonElement | null>
}

/** The tab remains the selected identity; its editor is a sibling, never a nested control. */
export function SessionChatTitle({ chat, scope, children }: {
  chat: ProjectSessionChat
  scope: ProjectSessionChatScope
  children: (trigger: ChatTitleTrigger) => ReactNode
}) {
  const queryClient = useQueryClient()
  const queryKey = projectSessionChatsQueryKey(scope)
  const inputRef = useRef<HTMLInputElement>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const lifetime = useRef({ active: true })
  const editOpen = useRef(false)
  const submitting = useRef(false)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(chat.title)
  const [error, setError] = useState<{ message: string; left: number; top: number } | null>(null)
  const errorId = useId()

  // The caller keys this owner by viewer and full origin. Old callbacks may not
  // recreate a cleared query, refetch under new credentials, or move new focus.
  useEffect(() => {
    const current = { active: true }
    lifetime.current = current
    return () => { current.active = false }
  }, [])
  useEffect(() => { if (!editing) setDraft(chat.title) }, [chat.title, editing])
  useEffect(() => {
    if (editing) { inputRef.current?.focus(); inputRef.current?.select() }
  }, [editing])

  function parentIsCurrent(viewerId: string | undefined) {
    const account = queryClient.getQueryData<UserAccount>(QUERY_KEYS.user.account)
    return Boolean(viewerId && account?.user.id === viewerId
      && account.organization?.public_id === scope.organizationPublicId
      && account.project?.project_id === scope.projectPublicId
      && account.chat_session?.session_hash === scope.sessionHash)
  }
  function canSettleParent(viewerId: string | undefined, context: { query: unknown } | undefined) {
    return Boolean(context && parentIsCurrent(viewerId)
      && queryClient.getQueryCache().find({ queryKey, exact: true }) === context.query)
  }

  const rename = useMutation({
    mutationFn: ({ title, owner, viewerId }: { title: string; owner: { active: boolean }; viewerId: string | undefined }) => {
      if (!owner.active || !parentIsCurrent(viewerId)) throw new Error('The chat changed before its name could be saved.')
      return updateProjectSessionChat(scope, chat.chatHash, { title })
    },
    onMutate: async ({ title, owner, viewerId }) => {
      await queryClient.cancelQueries({ queryKey })
      const query = queryClient.getQueryCache().find({ queryKey, exact: true })
      if (!owner.active || !parentIsCurrent(viewerId) || !query) return undefined
      const previous = queryClient.getQueryData<ProjectSessionChats>(queryKey)
      queryClient.setQueryData<ProjectSessionChats>(queryKey, current => current ? {
        ...current,
        items: current.items.map(item => item.chatHash === chat.chatHash ? { ...item, title } : item),
      } : current)
      setEditing(false)
      triggerRef.current?.focus()
      return { query, previousTitle: previous?.items.find(item => item.chatHash === chat.chatHash)?.title }
    },
    onError: (failure, { owner, title, viewerId }, context) => {
      // Another child may still use this exact parent query. Roll back only this
      // optimistic title, preserving concurrent names, order, unread/open state.
      // A cleared/recreated auth cache or a different active parent is inert.
      if (canSettleParent(viewerId, context) && context?.previousTitle !== undefined) {
        queryClient.setQueryData<ProjectSessionChats>(queryKey, current => current ? {
          ...current, items: current.items.map(item => item.chatHash === chat.chatHash && item.title === title
            ? { ...item, title: context.previousTitle! } : item),
        } : current)
      }
      if (!owner.active) return
      const bounds = triggerRef.current?.getBoundingClientRect()
      setError({ message: failure instanceof Error ? failure.message : 'Chat name could not be saved.',
        left: Math.max(8, Math.min(bounds?.left ?? 8, window.innerWidth - 288)), top: (bounds?.bottom ?? 36) + 4 })
      editOpen.current = true
      setEditing(true)
    },
    onSuccess: (updated, { title, viewerId }, context) => {
      if (!canSettleParent(viewerId, context)) return
      queryClient.setQueryData<ProjectSessionChats>(queryKey, current => current ? {
        ...current, items: current.items.map(item => item.chatHash === updated.chatHash && item.title === title
          ? { ...item, title: updated.title } : item),
      } : current)
    },
    onSettled: (_data, _error, { owner, viewerId }, context) => {
      if (!owner.active || !canSettleParent(viewerId, context)) return
      submitting.current = false
      void queryClient.invalidateQueries({ queryKey })
    },
  })

  function cancel() {
    editOpen.current = false
    setDraft(chat.title)
    setError(null)
    setEditing(false)
    triggerRef.current?.focus()
  }
  function commit() {
    if (!editOpen.current || submitting.current) return
    const title = draft.trim()
    if (!title || title === chat.title) { cancel(); return }
    // Lock synchronously: Enter and its resulting blur are a single commit.
    editOpen.current = false
    submitting.current = true
    setError(null)
    rename.mutate({ title, owner: lifetime.current, viewerId: queryClient.getQueryData<UserAccount>(QUERY_KEYS.user.account)?.user.id })
  }
  function beginRename() {
    if (submitting.current) return
    setDraft(chat.title)
    setError(null)
    editOpen.current = true
    setEditing(true)
  }

  return (
    <div className="relative flex h-full min-w-0 flex-1" data-testid="active-chat-title-owner">
      {children({ beginRename, editing, pending: rename.isPending, triggerRef })}
      {editing && <input
        aria-label="Chat name"
        aria-describedby={error ? errorId : undefined}
        aria-invalid={Boolean(error)}
        className="absolute inset-x-1 top-1 h-7 min-w-0 rounded-sm border border-border bg-background px-1.5 text-xs text-foreground outline-none focus-visible:ring-1 focus-visible:ring-ring"
        data-testid="active-chat-title-input"
        disabled={rename.isPending}
        onBlur={commit}
        onChange={event => setDraft(event.currentTarget.value)}
        onKeyDown={event => {
          event.stopPropagation()
          if (event.key === 'Enter') { event.preventDefault(); commit() }
          else if (event.key === 'Escape') { event.preventDefault(); cancel() }
        }}
        ref={inputRef}
        value={draft}
      />}
      {error && createPortal(<div className="fixed z-50 max-w-[calc(100vw-16px)] rounded-sm border border-destructive bg-background p-2 text-xs text-foreground shadow-md"
        id={errorId} role="alert" style={{ left: error.left, top: error.top, width: 280 }}>{error.message}</div>, document.body)}
    </div>
  )
}
