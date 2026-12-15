'use client'

import {
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type DragEvent,
  type KeyboardEvent,
  type ReactNode,
} from 'react'

import { IconTooltip } from '@/components/ui/icon-tooltip'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { cn } from '@/lib/cn'
import type { ChatTitleTrigger } from './SessionChatTitle'

export const MAX_OPEN_SESSION_CHATS = 4

export type SessionChatTab = {
  chatHash: string
  hasUnread?: boolean
  isMain?: boolean
  title: string
}

type SessionChatTabsProps = {
  activeChatHash: string
  chats: SessionChatTab[]
  leading?: ReactNode
  creating?: boolean
  onCloseChat: (chatHash: string) => void
  onReorderChats: (chatHashes: string[]) => void
  onSelectChat: (chatHash: string) => void
  reordering?: boolean
  renderActiveTab?: (trigger: (state?: ChatTitleTrigger) => ReactNode) => ReactNode
  /** Connection status and conversation actions beside the bounded tab strip. */
  trailing?: ReactNode
}

type DropTarget = {
  chatHash: string
  edge: 'after' | 'before'
}

const CHAT_TAB_DRAG_TYPE = 'application/x-pdo-chat-tab'

/**
 * VS Code / Cursor-style editor flap tabs for open child chats.
 * Full-height rectangular flaps on the column chrome top row.
 */
export const CHAT_TAB_MIN_WIDTH_PX = 80
export const CHAT_TAB_MAX_WIDTH_PX = 180

function movedChatHashes(
  chats: SessionChatTab[],
  sourceHash: string,
  targetHash: string,
  edge: DropTarget['edge'],
) {
  if (sourceHash === targetHash) return chats.map((chat) => chat.chatHash)
  const source = chats.find((chat) => chat.chatHash === sourceHash)
  if (!source) return chats.map((chat) => chat.chatHash)
  const remaining = chats.filter((chat) => chat.chatHash !== sourceHash)
  const targetIndex = remaining.findIndex((chat) => chat.chatHash === targetHash)
  if (targetIndex < 0) return chats.map((chat) => chat.chatHash)
  const insertionIndex = edge === 'before' ? targetIndex : targetIndex + 1
  remaining.splice(insertionIndex, 0, source)
  return remaining.map((chat) => chat.chatHash)
}

function CloseIcon() {
  // className must include `size-*` so TabsTrigger's
  // `[&_svg:not([class*='size-'])]:size-4` does not force 16px.
  return (
    <svg
      aria-hidden="true"
      className="size-3 shrink-0"
      fill="currentColor"
      focusable="false"
      height="12"
      viewBox="0 0 256 256"
      width="12"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="M208.49,191.51a12,12,0,0,1-17,17L128,145,64.49,208.49a12,12,0,0,1-17-17L111,128,47.51,64.49a12,12,0,0,1,17-17L128,111l63.51-63.52a12,12,0,0,1,17,17L145,128Z" />
    </svg>
  )
}

export function SessionChatTabs({
  activeChatHash,
  chats,
  leading,
  creating = false,
  onCloseChat,
  onReorderChats,
  onSelectChat,
  reordering = false,
  renderActiveTab,
  trailing,
}: SessionChatTabsProps) {
  const tabsRowRef = useRef<HTMLElement | null>(null)
  const pendingKeyboardFocusRef = useRef<{
    chatHash: string
  } | null>(null)
  const [draggedChatHash, setDraggedChatHash] = useState<string | null>(null)
  const [dropTarget, setDropTarget] = useState<DropTarget | null>(null)

  useEffect(() => {
    const pending = pendingKeyboardFocusRef.current
    if (!pending || !chats.some((chat) => chat.chatHash === pending.chatHash)) return
    const frame = window.requestAnimationFrame(() => {
      tabsRowRef.current
        ?.querySelector<HTMLElement>(`[data-chat-hash="${CSS.escape(pending.chatHash)}"]`)
        ?.focus()
      if (!reordering) pendingKeyboardFocusRef.current = null
    })
    return () => window.cancelAnimationFrame(frame)
  }, [chats, reordering])

  useEffect(() => {
    tabsRowRef.current?.querySelector<HTMLElement>(`[data-chat-hash="${CSS.escape(activeChatHash)}"]`)
      ?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [activeChatHash, chats])

  if (chats.length > MAX_OPEN_SESSION_CHATS) {
    throw new Error(`Session chat tabs cannot exceed ${MAX_OPEN_SESSION_CHATS} open chats.`)
  }

  // Always show open chats as tabs — including the single main chat on a
  // brand-new project/session. Hiding until length >= 2 left first-load with
  // an empty strip and a disconnected "New Conversation" title row.
  const showTabs = chats.length >= 1
  if (!showTabs && !trailing && !leading) return null

  const interactionsLocked = creating || reordering
  // Last open chat cannot be closed; keep the X out of the only remaining tab.
  const canCloseTabs = chats.length > 1

  const commitReorder = (
    sourceHash: string,
    targetHash: string,
    edge: DropTarget['edge'],
  ) => {
    const current = chats.map((chat) => chat.chatHash)
    const reordered = movedChatHashes(chats, sourceHash, targetHash, edge)
    if (reordered.some((chatHash, index) => chatHash !== current[index])) {
      onReorderChats(reordered)
    }
  }

  const handleTabKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    chatHash: string,
  ) => {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return
    if (interactionsLocked) return
    const sourceIndex = chats.findIndex((chat) => chat.chatHash === chatHash)
    if (sourceIndex < 0) return
    const offset = event.key === 'ArrowLeft' ? -1 : 1
    const targetIndex = event.altKey
      ? sourceIndex + offset
      : (sourceIndex + offset + chats.length) % chats.length
    if (event.altKey && (
      targetIndex < 0
      || targetIndex >= chats.length
    )) return
    event.preventDefault()
    event.stopPropagation()
    if (!event.altKey) {
      const targetChat = chats[targetIndex]
      tabsRowRef.current
        ?.querySelector<HTMLElement>(`[data-chat-hash="${CSS.escape(targetChat.chatHash)}"]`)
        ?.focus()
      onSelectChat(targetChat.chatHash)
      return
    }
    const reordered = chats.map((chat) => chat.chatHash)
    const [moved] = reordered.splice(sourceIndex, 1)
    reordered.splice(targetIndex, 0, moved)
    event.currentTarget.blur()
    pendingKeyboardFocusRef.current = { chatHash }
    onReorderChats(reordered)
  }

  const tabListStyle: CSSProperties = {
    display: 'flex',
    flexDirection: 'row',
    flexWrap: 'nowrap',
    alignItems: 'stretch',
    width: 'auto',
    maxWidth: 'none',
    minWidth: 0,
    height: '100%',
    gap: 0,
    padding: 0,
    justifyContent: 'flex-start',
    overflowX: 'auto',
    overflowY: 'hidden',
    scrollbarWidth: 'none',
  }

  const trailingStyle: CSSProperties = {
    display: 'flex',
    flexShrink: 0,
    alignItems: 'center',
    justifyContent: 'flex-end',
    gap: 2,
    paddingLeft: 6,
    height: '100%',
  }

  const tabItemStyle: CSSProperties = {
    display: 'flex',
    width: 'auto',
    minWidth: CHAT_TAB_MIN_WIDTH_PX,
    maxWidth: CHAT_TAB_MAX_WIDTH_PX,
    flex: '0 0 auto',
    height: '100%',
    alignItems: 'center',
  }

  return (
    <header
      className={cn(
        'flex min-w-0 shrink-0 items-stretch overflow-hidden text-foreground',
        'border-b border-border bg-[color-mix(in_oklab,var(--muted)_35%,transparent)]',
      )}
      data-testid="chat-column-tabs-row"
      data-workbench-column-chrome-row=""
      ref={tabsRowRef}
      style={{ height: 'var(--shell-chrome-header, 36px)' }}
    >
      {leading}
      {showTabs ? (
        <Tabs
          className="!flex h-full min-w-0 shrink !flex-row items-stretch gap-0 overflow-hidden"
          onValueChange={onSelectChat}
          value={activeChatHash}
        >
          <TabsList
            aria-label="Chats"
            className="!m-0 !h-full !w-auto !min-w-0 !max-w-none !rounded-none !bg-transparent !p-0 text-muted-foreground !shadow-none"
            role="tablist"
            style={tabListStyle}
            variant="default"
          >
            {chats.map((chat) => (
              <div
                className={cn(
                  'group/chat-tab relative h-full',
                  'before:pointer-events-none before:absolute before:inset-y-1 before:z-20 before:w-px before:bg-ring before:opacity-0',
                  'data-[dragging=true]:opacity-60',
                  'data-[drop-edge=after]:before:right-0 data-[drop-edge=after]:before:opacity-100',
                  'data-[drop-edge=before]:before:left-0 data-[drop-edge=before]:before:opacity-100',
                )}
                data-dragging={draggedChatHash === chat.chatHash}
                data-drop-edge={dropTarget?.chatHash === chat.chatHash ? dropTarget.edge : undefined}
                draggable={!interactionsLocked}
                key={chat.chatHash}
                onDragEnd={() => {
                  setDraggedChatHash(null)
                  setDropTarget(null)
                }}
                onDragLeave={(event) => {
                  if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                    setDropTarget((current) => current?.chatHash === chat.chatHash ? null : current)
                  }
                }}
                onDragOver={(event) => {
                  const sourceHash = draggedChatHash
                    ?? event.dataTransfer.getData(CHAT_TAB_DRAG_TYPE)
                  if (!sourceHash || sourceHash === chat.chatHash) return
                  event.preventDefault()
                  event.dataTransfer.dropEffect = 'move'
                  const bounds = event.currentTarget.getBoundingClientRect()
                  setDropTarget({
                    chatHash: chat.chatHash,
                    edge: event.clientX < bounds.left + bounds.width / 2 ? 'before' : 'after',
                  })
                }}
                onDragStart={(event: DragEvent<HTMLDivElement>) => {
                  if ((event.target as HTMLElement).closest('[data-chat-close="true"], input')) {
                    event.preventDefault()
                    return
                  }
                  event.dataTransfer.effectAllowed = 'move'
                  event.dataTransfer.setData(CHAT_TAB_DRAG_TYPE, chat.chatHash)
                  event.dataTransfer.setData('text/plain', chat.chatHash)
                  setDraggedChatHash(chat.chatHash)
                }}
                onDrop={(event) => {
                  event.preventDefault()
                  const sourceHash = event.dataTransfer.getData(CHAT_TAB_DRAG_TYPE)
                    || draggedChatHash
                  const target = dropTarget?.chatHash === chat.chatHash
                    ? dropTarget
                    : { chatHash: chat.chatHash, edge: 'before' as const }
                  if (sourceHash) commitReorder(sourceHash, target.chatHash, target.edge)
                  setDraggedChatHash(null)
                  setDropTarget(null)
                }}
                role="presentation"
                style={tabItemStyle}
              >
                {(() => {
                  const trigger = (title?: ChatTitleTrigger) => (
                    <TabsTrigger
                      aria-label={[chat.title, chat.hasUnread ? 'unread' : null].filter(Boolean).join(', ')}
                      aria-busy={title?.pending || undefined}
                      className={cn(
                        '!inline-flex h-full min-h-0 min-w-0 flex-1 cursor-default items-center justify-start gap-1 rounded-none border-0 bg-transparent px-2.5 py-0',
                        'text-left text-xs font-normal leading-none text-muted-foreground shadow-none after:!hidden',
                        'hover:bg-muted hover:text-foreground focus-visible:z-10 focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring',
                        'data-active:bg-background data-active:text-foreground data-active:shadow-[inset_0_1px_0_0_var(--border)]',
                        title?.editing && 'pointer-events-none',
                      )}
                      data-chat-hash={chat.chatHash}
                      data-closable={canCloseTabs ? 'true' : 'false'}
                      data-main-chat={chat.isMain ? 'true' : 'false'}
                      disabled={interactionsLocked}
                      onAuxClick={event => {
                        if (event.button === 1 && canCloseTabs && !interactionsLocked) {
                          event.preventDefault(); onCloseChat(chat.chatHash)
                        }
                      }}
                      onDoubleClick={title?.beginRename}
                      onKeyDown={event => {
                        if (event.key === 'F2' && title) { event.preventDefault(); title.beginRename(); return }
                        handleTabKeyDown(event, chat.chatHash)
                      }}
                      ref={title?.triggerRef}
                      role="tab"
                      title={chat.title}
                      value={chat.chatHash}
                    >
                      <span className="min-w-0 flex-1 truncate whitespace-nowrap">{chat.title}</span>
                      {chat.hasUnread && <span aria-hidden="true" className="size-1.5 shrink-0 rounded-full bg-foreground" />}
                    </TabsTrigger>
                  )
                  return chat.chatHash === activeChatHash && renderActiveTab ? renderActiveTab(trigger) : trigger()
                })()}
                {canCloseTabs && <IconTooltip label={`Close ${chat.title}`}>
                  <button
                    aria-label={`Close ${chat.title}`}
                    className="mr-1 inline-flex size-5 shrink-0 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:opacity-40"
                    data-chat-close="true"
                    data-testid={`close-chat-${chat.chatHash}`}
                    disabled={interactionsLocked}
                    onClick={event => { event.stopPropagation(); onCloseChat(chat.chatHash) }}
                    onPointerDown={event => event.stopPropagation()}
                    type="button"
                  ><CloseIcon /></button>
                </IconTooltip>}
              </div>
            ))}
          </TabsList>
        </Tabs>
      ) : (
        <div className="min-w-0 flex-1" />
      )}
      {trailing ? (
        <div data-testid="chat-column-tabs-trailing" style={trailingStyle}>
          {trailing}
        </div>
      ) : null}
    </header>
  )
}
