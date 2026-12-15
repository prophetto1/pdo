import { useMemo, useState } from 'react'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  IconCheck,
  IconCornerDownLeft,
  IconDots,
  IconEye,
  IconX,
} from '@tabler/icons-react'
import type { ToolUIPart } from 'ai'

import {
  Confirmation,
  ConfirmationAccepted,
  ConfirmationAction,
  ConfirmationActions,
  ConfirmationRejected,
  ConfirmationTitle,
} from '@/components/ai-elements/confirmation'
import { Message, MessageContent } from '@/components/ai-elements/message'
import {
  Tool,
  ToolContent,
  ToolHeader,
  ToolInput,
} from '@/components/ai-elements/tool'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { ScrollArea } from '@/components/ui/scroll-area'
import { cn } from '@/lib/cn'
import type { PdoRoomMessage } from '@/hooks/use-pdo-room'
import {
  getTerminalRuntimes,
  getTerminalSnapshot,
  sendTerminalInput,
} from '@/lib/terminal-api'

type CardMeta = {
  agent: string
  reason: 'approval' | 'stuck'
  hint: string
  detected_at: number
}

export function parseApprovalCardMeta(message: PdoRoomMessage): CardMeta | null {
  const meta = message.metadata
  if (!meta || meta.card !== 'agent_attention.v1') {
    return null
  }
  const agent = typeof meta.agent === 'string' ? meta.agent : ''
  if (!agent) {
    return null
  }
  return {
    agent,
    detected_at: typeof meta.detected_at === 'number' ? meta.detected_at : 0,
    hint: typeof meta.hint === 'string' ? meta.hint : '',
    reason: meta.reason === 'stuck' ? 'stuck' : 'approval',
  }
}

type CardStatus = 'pending' | 'resolved' | 'offline'

type ApprovalAction = {
  id: string
  label: string
  keys: string
  variant: 'default' | 'outline' | 'ghost'
}

const DEFAULT_APPROVAL_ACTIONS: ApprovalAction[] = [
  { id: 'yes', keys: '1', label: 'Yes', variant: 'default' },
  { id: 'yes-session', keys: '2', label: "Yes, don't ask again", variant: 'outline' },
  { id: 'no', keys: '3', label: 'No', variant: 'ghost' },
]

function approvalId(message: PdoRoomMessage, meta: CardMeta) {
  return [
    'terminal',
    meta.reason,
    meta.agent,
    message.uid ?? message.id ?? meta.detected_at,
  ].join(':')
}

function toolInput(meta: CardMeta, status: CardStatus) {
  return {
    agent: meta.agent,
    detected_at: meta.detected_at,
    hint: meta.hint || null,
    reason: meta.reason,
    status,
  }
}

function toolState(status: CardStatus): ToolUIPart['state'] {
  if (status === 'pending') {
    return 'approval-requested'
  }
  if (status === 'resolved') {
    return 'approval-responded'
  }
  return 'output-denied'
}

export function ChatApprovalCard({ message }: { message: PdoRoomMessage }) {
  const meta = parseApprovalCardMeta(message)
  const queryClient = useQueryClient()
  const [customKeys, setCustomKeys] = useState('')
  const [keysOpen, setKeysOpen] = useState(false)
  const [screenOpen, setScreenOpen] = useState(false)

  const runtimes = useQuery({
    queryFn: getTerminalRuntimes,
    queryKey: ['terminal-runtimes'],
    refetchInterval: 3000,
  })

  const snapshot = useQuery({
    enabled: screenOpen && Boolean(meta),
    queryFn: () => getTerminalSnapshot(meta?.agent ?? ''),
    queryKey: ['terminal-snapshot', meta?.agent],
    refetchInterval: screenOpen ? 3000 : false,
  })

  const input = useMutation({
    mutationFn: (keys: string) => sendTerminalInput(meta?.agent ?? '', keys),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ['terminal-runtimes'] })
    },
  })

  const status: CardStatus = useMemo(() => {
    if (!meta) {
      return 'offline'
    }
    const entry = runtimes.data?.agents.find((a) => a.name === meta.agent)
    if (!entry?.registered) {
      return 'offline'
    }
    if (entry.approval_needed) {
      return 'pending'
    }
    const snapshotTimeMs = Date.now() - entry.snapshot_age_ms
    return snapshotTimeMs > meta.detected_at * 1000 ? 'resolved' : 'pending'
  }, [meta, runtimes.data])

  if (!meta) {
    return <div className="text-ui-sm text-ink-3">{message.text}</div>
  }

  const actionable = status === 'pending'
  const state = toolState(status)
  const approval = status === 'pending'
    ? { id: approvalId(message, meta) }
    : status === 'resolved'
      ? { approved: true, id: approvalId(message, meta) }
      : { approved: false, id: approvalId(message, meta), reason: 'agent offline' }
  const title = meta.reason === 'stuck'
    ? `${meta.agent} looks stuck`
    : `${meta.agent} needs approval`
  const request = meta.reason === 'stuck'
    ? 'The terminal screen has not changed. Inspect it or send a recovery keystroke.'
    : meta.hint || 'The agent terminal is waiting for a human approval.'
  const send = (keys: string) => {
    if (actionable) {
      input.mutate(keys)
    }
  }
  const sendFromMenu = (keys: string) => {
    send(keys)
    setKeysOpen(false)
  }

  return (
    <Message
      className="my-1 w-full max-w-xl justify-start"
      data-testid="chat-approval-card"
      from="assistant"
    >
      <MessageContent className="w-full gap-3 border border-border bg-card p-3 text-card-foreground shadow-sm">
        <Confirmation
          approval={approval}
          className="gap-3 border-border bg-transparent p-0"
          state={state}
        >
          <ConfirmationTitle className="flex min-w-0 items-center gap-2 text-sm">
            {status === 'resolved' ? (
              <IconCheck aria-hidden className="size-4 shrink-0 text-success" />
            ) : status === 'offline' ? (
              <IconX aria-hidden className="size-4 shrink-0 text-muted-foreground" />
            ) : (
              <span
                aria-hidden
                className={cn(
                  'size-2 shrink-0 rounded-full',
                  meta.reason === 'stuck' ? 'bg-destructive' : 'bg-warning',
                )}
              />
            )}
            <span className="min-w-0 flex-1 truncate font-medium text-foreground">
              {title}
            </span>
            <Badge className="shrink-0 rounded-full" variant="secondary">
              {status === 'pending' ? 'awaiting approval' : status}
            </Badge>
          </ConfirmationTitle>

          <div className="rounded-md border border-border/70 bg-muted/30 px-2.5 py-2">
            <p className="whitespace-pre-wrap break-words text-sm text-foreground">{request}</p>
          </div>

          <ConfirmationAccepted>
            <div className="flex items-center gap-2 text-sm text-success">
              <IconCheck aria-hidden className="size-4" />
              Terminal approval was actioned.
            </div>
          </ConfirmationAccepted>

          <ConfirmationRejected>
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <IconX aria-hidden className="size-4" />
              Agent runtime is not currently available.
            </div>
          </ConfirmationRejected>

          <Tool className="mb-0 border-border bg-background/40" defaultOpen={false}>
            <ToolHeader
              state={state}
              title={meta.reason === 'stuck' ? 'terminal_attention' : 'terminal_approval'}
              toolName={meta.reason === 'stuck' ? 'terminal_attention' : 'terminal_approval'}
              type="dynamic-tool"
            />
            <ToolContent className="p-3">
              <ToolInput input={toolInput(meta, status)} />
            </ToolContent>
          </Tool>

          <ConfirmationActions className="flex-wrap justify-start self-stretch">
            {DEFAULT_APPROVAL_ACTIONS.map((action) => (
              <ConfirmationAction
                disabled={!actionable || input.isPending}
                key={action.id}
                onClick={() => send(action.keys)}
                variant={action.variant}
              >
                {action.label}
              </ConfirmationAction>
            ))}
          </ConfirmationActions>
        </Confirmation>

        <div className="flex items-center gap-1.5">
          <Popover onOpenChange={setKeysOpen} open={keysOpen}>
            <PopoverTrigger asChild>
              <Button
                aria-label="More keys"
                className="h-7 gap-1 px-2 text-ink-3"
                disabled={!actionable}
                size="sm"
                variant="ghost"
              >
                <IconDots className="size-4" />
                keys
              </Button>
            </PopoverTrigger>
            <PopoverContent align="start" className="w-56 p-2">
              <div className="flex items-center gap-1.5">
                <Button className="h-7 flex-1" onClick={() => sendFromMenu('2')} size="sm" variant="outline">
                  2
                </Button>
                <Button className="h-7 flex-1" onClick={() => sendFromMenu('y')} size="sm" variant="outline">
                  y
                </Button>
                <Button
                  aria-label="Send Enter"
                  className="h-7 flex-1"
                  onClick={() => sendFromMenu('')}
                  size="sm"
                  variant="outline"
                >
                  <IconCornerDownLeft className="size-4" />
                </Button>
              </div>
              <Input
                className="mt-1.5 h-7"
                onChange={(event) => setCustomKeys(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && customKeys) {
                    sendFromMenu(customKeys)
                    setCustomKeys('')
                  }
                }}
                placeholder="custom keys, Enter to send"
                value={customKeys}
              />
            </PopoverContent>
          </Popover>

        <Popover onOpenChange={setScreenOpen} open={screenOpen}>
          <PopoverTrigger asChild>
            <Button
              aria-label="View screen"
              className="size-7 text-ink-3"
              size="icon"
              variant="ghost"
            >
              <IconEye className="size-4" />
            </Button>
          </PopoverTrigger>
          <PopoverContent align="end" className="w-[32rem] max-w-[90vw] p-0">
            <ScrollArea className="h-64 rounded-md border border-border bg-muted/30">
              <pre className="whitespace-pre-wrap p-3 font-mono text-xs leading-snug text-foreground">
                {snapshot.data?.snapshot?.text ?? 'No snapshot available.'}
              </pre>
            </ScrollArea>
          </PopoverContent>
        </Popover>
      </div>
      </MessageContent>
    </Message>
  )
}
