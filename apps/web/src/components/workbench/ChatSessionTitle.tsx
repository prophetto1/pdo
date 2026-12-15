'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'

import { IconTooltip } from '@/components/ui/icon-tooltip'
import { cn } from '@/lib/cn'
import {
  applyOptimisticConversationTitle,
  restoreConversationTitleSnapshot,
  type ConversationTitleCacheSnapshot,
} from '@/lib/conversation-title-cache'
import { typographyStyle } from '@/lib/design-system'
import { getConversation, updateConversationTitle } from '@/lib/home-start-api'

type ChatSessionTitleProps = {
  className?: string
  organizationPublicId: string
  projectPublicId: string
  sessionHash: string
}

export function ChatSessionTitle({
  className,
  organizationPublicId,
  projectPublicId,
  sessionHash,
}: ChatSessionTitleProps) {
  const queryClient = useQueryClient()
  const inputRef = useRef<HTMLInputElement>(null)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const [pendingTitle, setPendingTitle] = useState<string | null>(null)
  const projectScope = { organizationPublicId, projectPublicId }
  const conversationKey = [
    'conversation',
    organizationPublicId,
    projectPublicId,
    sessionHash,
  ] as const
  const recentConversationsKey = [
    'home-start',
    'recent-conversations',
    organizationPublicId,
    projectPublicId,
  ] as const

  const conversationQuery = useQuery({
    queryKey: conversationKey,
    queryFn: () => getConversation(sessionHash, projectScope),
    enabled: Boolean(sessionHash),
  })

  const title = pendingTitle ?? conversationQuery.data?.title?.trim() ?? 'New Conversation'

  const renameMutation = useMutation({
    mutationFn: (nextTitle: string) =>
      updateConversationTitle(sessionHash, nextTitle, projectScope),
    onMutate: async (nextTitle): Promise<ConversationTitleCacheSnapshot> => {
      await queryClient.cancelQueries({ queryKey: conversationKey })
      await queryClient.cancelQueries({ queryKey: recentConversationsKey })
      setPendingTitle(nextTitle)
      setEditing(false)
      return applyOptimisticConversationTitle(queryClient, projectScope, sessionHash, nextTitle)
    },
    onError: (_error, _nextTitle, snapshot) => {
      restoreConversationTitleSnapshot(queryClient, projectScope, sessionHash, snapshot)
      setPendingTitle(null)
      setDraft(snapshot?.conversation?.title?.trim() || title)
      setEditing(true)
    },
    onSuccess: (updated) => {
      setPendingTitle(null)
      queryClient.setQueryData(conversationKey, updated)
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: recentConversationsKey })
    },
  })

  useEffect(() => {
    if (editing) {
      setDraft(title)
      inputRef.current?.focus()
      inputRef.current?.select()
    }
  }, [editing, title])

  const commitRename = useCallback(() => {
    const nextTitle = draft.trim()
    if (!nextTitle || nextTitle === title) {
      setEditing(false)
      return
    }
    renameMutation.mutate(nextTitle)
  }, [draft, renameMutation, title])

  const cancelRename = useCallback(() => {
    setDraft(title)
    setEditing(false)
  }, [title])

  if (editing) {
    return (
      <input
        aria-label="Chat name"
        className={cn(
          'min-w-0 flex-1 truncate rounded-sm border border-border bg-background px-1.5 py-0.5 text-foreground outline-none ring-ring focus-visible:ring-2',
          className
        )}
        disabled={renameMutation.isPending}
        onBlur={commitRename}
        onChange={(event) => setDraft(event.currentTarget.value)}
        onDoubleClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === 'Enter') {
            event.preventDefault()
            commitRename()
          }
          if (event.key === 'Escape') {
            event.preventDefault()
            cancelRename()
          }
        }}
        ref={inputRef}
        style={typographyStyle('workbench.sessionTitle')}
        value={draft}
      />
    )
  }

  return (
    <IconTooltip label="Double-click to rename">
      <button
        className={cn('min-w-0 flex-1 truncate text-left text-foreground', className)}
        onDoubleClick={() => setEditing(true)}
        style={typographyStyle('workbench.sessionTitle')}
        type="button"
      >
        {title}
      </button>
    </IconTooltip>
  )
}
